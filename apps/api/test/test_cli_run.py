import json
import signal

from fixtures.pipeline import make_campaign, make_lead, make_mailbox
from sqlalchemy import func, select

from nod.cli import main, run_commands
from nod.config import get_settings
from nod.db.models import Contact, Mailbox
from nod.worker.scheduler import Every, Job


class FakeEngine:
    def __init__(self) -> None:
        self.disposed = False

    def dispose(self) -> None:
        self.disposed = True


def test_serve_binds_loopback_8400(cli_env, clean_root_logger, monkeypatch, tmp_path) -> None:
    calls: dict = {}

    def fake_run(app, **kwargs) -> None:
        calls["app"] = app
        calls.update(kwargs)

    monkeypatch.setattr(run_commands.uvicorn, "run", fake_run)
    assert main(["serve"]) == 0
    assert calls["host"] == "127.0.0.1"
    assert calls["port"] == 8400
    assert calls["log_config"] is None
    assert (tmp_path / "logs" / "api.log").exists()


def test_worker_exits_cleanly_on_ctrl_c(cli_env, clean_root_logger, monkeypatch) -> None:
    def interrupted(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(run_commands, "run", interrupted)
    assert main(["worker"]) == 0


def test_ctrl_c_sets_the_stop_event_instead_of_interrupting(
    cli_env, clean_root_logger, monkeypatch
) -> None:
    seen: dict = {}

    def run_then_ctrl_c(_factory, *, stop, **_kwargs) -> int:
        signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
        seen["stopped"] = stop.is_set()
        return 0

    monkeypatch.setattr(run_commands, "run", run_then_ctrl_c)
    assert main(["worker"]) == 0
    assert seen == {"stopped": True}


def test_worker_restores_the_signal_handlers_on_exit(
    cli_env, clean_root_logger, monkeypatch
) -> None:
    before = {sig: signal.getsignal(sig) for sig in run_commands.STOP_SIGNALS}
    monkeypatch.setattr(run_commands, "run", lambda *_args, **_kwargs: 0)
    assert main(["worker"]) == 0
    assert {sig: signal.getsignal(sig) for sig in run_commands.STOP_SIGNALS} == before


def test_worker_logs_the_stop_and_disposes_its_engine(
    cli_env, clean_root_logger, monkeypatch, tmp_path
) -> None:
    engine = FakeEngine()
    monkeypatch.setattr(run_commands, "make_engine", lambda _url: engine)
    monkeypatch.setattr(run_commands, "refuse_live_with_unsafe_base", lambda *_args: None)
    monkeypatch.setattr(run_commands, "refuse_live_without_signing_and_address", lambda *_a: None)
    monkeypatch.setattr(run_commands, "run", lambda *_args, **_kwargs: 0)
    assert main(["worker"]) == 0
    assert engine.disposed
    assert "Worker stopping" in (tmp_path / "logs" / "worker.log").read_text(encoding="utf-8")


def test_run_job_cli_runs_one_job_and_prints_counts(cli_env, clean_root_logger, db, capsys) -> None:
    make_lead(db, campaign=make_campaign(db, mailbox=make_mailbox(db)))
    db.commit()
    assert main(["run-job", "take_leads"]) == 0
    counts = json.loads(capsys.readouterr().out)
    assert counts["created"] == 1
    assert db.scalar(select(func.count()).select_from(Contact)) == 1


def test_run_job_cli_refuses_an_unknown_job(cli_env, clean_root_logger, capsys) -> None:
    assert main(["run-job", "no_such_job"]) == 1
    captured = capsys.readouterr()
    assert "unknown job" in captured.err
    assert captured.out == ""


def test_run_job_cli_names_the_new_job_for_a_renamed_one(
    cli_env, clean_root_logger, capsys
) -> None:
    assert main(["run-job", "sent"]) == 1
    captured = capsys.readouterr()
    assert "unknown job" in captured.err
    assert "did you mean read_sent?" in captured.err
    assert captured.out == ""
    assert main(["run-job", "uncertain"]) == 1
    assert "did you mean resolve_uncertain?" in capsys.readouterr().err


def test_run_job_cli_exits_1_when_the_job_fails(
    cli_env, clean_root_logger, monkeypatch, capsys
) -> None:
    def broken(_session_factory, _now) -> dict[str, int]:
        raise RuntimeError("boom")

    monkeypatch.setattr(
        run_commands, "build_jobs", lambda _s, _f: [Job("take_leads", Every(60), broken)]
    )
    assert main(["run-job", "take_leads"]) == 1
    assert json.loads(capsys.readouterr().out) == {}


def test_run_job_logs_through_the_json_file_handler_and_prints_only_json(
    cli_env, clean_root_logger, monkeypatch, capsys, tmp_path
) -> None:
    def broken(_session_factory, _now) -> dict[str, int]:
        raise RuntimeError("boom")

    monkeypatch.setattr(
        run_commands, "build_jobs", lambda _s, _f: [Job("take_leads", Every(60), broken)]
    )
    assert main(["run-job", "take_leads"]) == 1

    captured = capsys.readouterr()
    assert captured.out.splitlines() == ["{}"]  # stdout carries the counts and nothing else
    log_file = tmp_path / "logs" / "run-job.log"
    records = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
    failed = [record for record in records if record["msg"] == "job take_leads failed"]
    assert len(failed) == 1
    assert "RuntimeError" in failed[0]["exc"]
    assert all(set(record) >= {"ts", "level", "logger", "msg"} for record in records)
    # The same JSON records go to stderr, never raw tracebacks from the last-resort handler.
    assert all(json.loads(line) for line in captured.err.splitlines() if line.strip())


def test_serve_and_worker_warn_while_the_unsubscribe_link_is_loopback(
    cli_env, clean_root_logger, monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(run_commands.uvicorn, "run", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(run_commands, "run", lambda *_args, **_kwargs: 0)
    monkeypatch.delenv("NOD_UNSUBSCRIBE_BASE_URL", raising=False)
    get_settings.cache_clear()

    assert main(["serve"]) == 0
    assert main(["worker"]) == 0

    for name in ("api", "worker"):
        text = (tmp_path / "logs" / f"{name}.log").read_text(encoding="utf-8")
        assert "unsubscribe_base_url points at a loopback host" in text
        assert "127.0.0.1:8400" not in text


def test_no_loopback_warning_with_a_public_unsubscribe_base(
    cli_env, clean_root_logger, monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(run_commands.uvicorn, "run", lambda *_args, **_kwargs: None)
    monkeypatch.setenv("NOD_UNSUBSCRIBE_BASE_URL", "https://outreach.example.com")
    get_settings.cache_clear()

    assert main(["serve"]) == 0

    assert "loopback" not in (tmp_path / "logs" / "api.log").read_text(encoding="utf-8")


def _live_mailbox(db) -> Mailbox:
    mailbox = make_mailbox(db, send_mode="live")
    db.commit()
    return mailbox


REAL_ADDRESS = "100 Main Street, Miami, FL 33101"
PLACEHOLDER_ADDRESS = "<street>, Miami, FL <zip>"


def _ready_for_live(monkeypatch) -> None:
    """A real postal address, the owner's name and one name for every mailbox: nothing else
    stops `live` here."""
    monkeypatch.setenv("NOD_POSTAL_ADDRESS", REAL_ADDRESS)
    monkeypatch.setenv("NOD_OWNER_NAME", "Pat Owner")
    monkeypatch.setenv("NOD_ASSISTANT_NAME", "Ada Test")


def test_worker_refuses_to_start_with_a_live_mailbox_and_a_loopback_base(
    cli_env, clean_root_logger, monkeypatch, db, capsys
) -> None:
    _live_mailbox(db)
    started: list[str] = []
    monkeypatch.setattr(run_commands, "run", lambda *_args, **_kwargs: started.append("worker"))
    monkeypatch.delenv("NOD_UNSUBSCRIBE_BASE_URL", raising=False)
    get_settings.cache_clear()

    assert main(["worker"]) == 1

    assert started == []
    error = capsys.readouterr().err
    assert "NOD_UNSUBSCRIBE_BASE_URL" in error
    assert "127.0.0.1" not in error


def test_run_job_refuses_with_a_live_mailbox_and_a_loopback_base(
    cli_env, clean_root_logger, monkeypatch, db, capsys
) -> None:
    _live_mailbox(db)
    ran: list[str] = []
    monkeypatch.setattr(run_commands, "run_job", lambda *_args: ran.append("job"))
    monkeypatch.delenv("NOD_UNSUBSCRIBE_BASE_URL", raising=False)
    get_settings.cache_clear()

    assert main(["run-job", "send"]) == 1

    captured = capsys.readouterr()
    assert ran == []
    assert "NOD_UNSUBSCRIBE_BASE_URL" in captured.err
    assert captured.out == ""


def test_serve_refuses_to_start_with_a_live_mailbox_and_a_non_https_base(
    cli_env, clean_root_logger, monkeypatch, db, capsys
) -> None:
    _live_mailbox(db)
    started: list[str] = []
    monkeypatch.setattr(
        run_commands.uvicorn, "run", lambda *_args, **_kwargs: started.append("api")
    )
    monkeypatch.setenv("NOD_UNSUBSCRIBE_BASE_URL", "http://outreach.example.com")
    get_settings.cache_clear()

    assert main(["serve"]) == 1

    assert started == []
    assert "NOD_UNSUBSCRIBE_BASE_URL" in capsys.readouterr().err


def test_a_live_mailbox_with_a_public_https_base_starts(
    cli_env, clean_root_logger, monkeypatch, db
) -> None:
    _live_mailbox(db)
    monkeypatch.setattr(run_commands.uvicorn, "run", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(run_commands, "run", lambda *_args, **_kwargs: 0)
    monkeypatch.setenv("NOD_UNSUBSCRIBE_BASE_URL", "https://outreach.example.com")
    _ready_for_live(monkeypatch)
    get_settings.cache_clear()

    assert main(["serve"]) == 0
    assert main(["worker"]) == 0


def test_a_loopback_base_without_a_live_mailbox_only_warns(
    cli_env, clean_root_logger, monkeypatch, db
) -> None:
    make_mailbox(db, send_mode="dry_run")
    db.commit()
    monkeypatch.setattr(run_commands, "run", lambda *_args, **_kwargs: 0)
    monkeypatch.delenv("NOD_UNSUBSCRIBE_BASE_URL", raising=False)
    get_settings.cache_clear()

    assert main(["worker"]) == 0


def test_worker_and_run_job_refuse_a_live_mailbox_whose_base_is_not_the_public_host(
    cli_env, clean_root_logger, monkeypatch, db, capsys
) -> None:
    """The panel's private address is https and not loopback, yet the public cannot open it."""
    _live_mailbox(db)
    started: list[str] = []
    monkeypatch.setattr(run_commands, "run", lambda *_args, **_kwargs: started.append("worker"))
    monkeypatch.setattr(run_commands, "run_job", lambda *_args: started.append("job"))
    monkeypatch.setenv("NOD_UNSUBSCRIBE_BASE_URL", "https://panel.example.com")
    monkeypatch.setenv("NOD_PUBLIC_HOST", "outreach.example.com")
    get_settings.cache_clear()

    assert main(["worker"]) == 1
    assert main(["run-job", "send"]) == 1

    assert started == []
    error = capsys.readouterr().err
    assert "NOD_PUBLIC_HOST" in error
    assert "panel.example.com" not in error


def test_a_live_mailbox_whose_base_is_the_public_host_starts(
    cli_env, clean_root_logger, monkeypatch, db
) -> None:
    _live_mailbox(db)
    monkeypatch.setattr(run_commands, "run", lambda *_args, **_kwargs: 0)
    monkeypatch.setenv("NOD_UNSUBSCRIBE_BASE_URL", "https://Outreach.Example.com./")
    monkeypatch.setenv("NOD_PUBLIC_HOST", "outreach.example.com")
    _ready_for_live(monkeypatch)
    get_settings.cache_clear()

    assert main(["worker"]) == 0


def _public_base(monkeypatch) -> None:
    monkeypatch.setenv("NOD_UNSUBSCRIBE_BASE_URL", "https://outreach.example.com")
    monkeypatch.setenv("NOD_PUBLIC_HOST", "outreach.example.com")


def _start_all(monkeypatch) -> list[str]:
    started: list[str] = []
    monkeypatch.setattr(
        run_commands.uvicorn, "run", lambda *_args, **_kwargs: started.append("api")
    )
    monkeypatch.setattr(run_commands, "run", lambda *_args, **_kwargs: started.append("worker"))
    monkeypatch.setattr(run_commands, "run_job", lambda *_args: started.append("job"))
    return started


def test_serve_refuses_to_start_with_a_live_mailbox_and_a_placeholder_address_or_no_name(
    cli_env, clean_root_logger, monkeypatch, db, capsys
) -> None:
    """The message names the mailbox ids and the variable, never the value."""
    mailbox = _live_mailbox(db)
    started = _start_all(monkeypatch)
    _public_base(monkeypatch)
    monkeypatch.setenv("NOD_ASSISTANT_NAME", "Ada Test")
    monkeypatch.setenv("NOD_OWNER_NAME", "Pat Owner")
    for address in (None, PLACEHOLDER_ADDRESS, "[street]"):
        if address is None:
            monkeypatch.delenv("NOD_POSTAL_ADDRESS", raising=False)
        else:
            monkeypatch.setenv("NOD_POSTAL_ADDRESS", address)
        get_settings.cache_clear()

        assert main(["serve"]) == 1
        assert main(["worker"]) == 1
        assert main(["run-job", "send"]) == 1

        error = capsys.readouterr().err
        assert error.count("NOD_POSTAL_ADDRESS") == 3
        assert f"mailbox(es) {mailbox.id}" in error
        assert PLACEHOLDER_ADDRESS not in error
        assert "Miami" not in error
        assert "<" not in error

    monkeypatch.setenv("NOD_POSTAL_ADDRESS", REAL_ADDRESS)
    monkeypatch.delenv("NOD_ASSISTANT_NAME")
    get_settings.cache_clear()

    assert main(["serve"]) == 1
    assert main(["worker"]) == 1
    assert main(["run-job", "send"]) == 1

    error = capsys.readouterr().err
    assert error.count("NOD_ASSISTANT_NAME") == 3
    assert f"mailbox(es) {mailbox.id}" in error
    assert "Main Street" not in error

    monkeypatch.setenv("NOD_ASSISTANT_NAME", "Ada Test")
    monkeypatch.delenv("NOD_OWNER_NAME")
    get_settings.cache_clear()

    assert main(["serve"]) == 1
    assert main(["worker"]) == 1
    assert main(["run-job", "send"]) == 1

    error = capsys.readouterr().err
    assert error.count("NOD_OWNER_NAME") == 3
    assert "Ada Test" not in error
    assert started == []


def test_a_mailbox_missing_from_a_names_list_stops_the_start_and_a_listed_one_starts(
    cli_env, clean_root_logger, monkeypatch, db, capsys
) -> None:
    mailbox = _live_mailbox(db)
    started = _start_all(monkeypatch)
    _public_base(monkeypatch)
    monkeypatch.setenv("NOD_POSTAL_ADDRESS", REAL_ADDRESS)
    monkeypatch.setenv("NOD_OWNER_NAME", "Pat Owner")
    monkeypatch.setenv("NOD_ASSISTANT_NAME", "other@send.example.com=Sam Reply")
    get_settings.cache_clear()

    assert main(["worker"]) == 1
    error = capsys.readouterr().err
    assert "NOD_ASSISTANT_NAME" in error
    assert "Sam Reply" not in error

    monkeypatch.setenv("NOD_ASSISTANT_NAME", f"{mailbox.address}=Sam Reply")
    get_settings.cache_clear()

    assert main(["worker"]) == 0
    assert started == ["worker"]


def test_a_placeholder_address_does_not_stop_a_start_without_a_live_mailbox(
    cli_env, clean_root_logger, monkeypatch, db
) -> None:
    make_mailbox(db)
    db.commit()
    started = _start_all(monkeypatch)
    _public_base(monkeypatch)
    monkeypatch.setenv("NOD_POSTAL_ADDRESS", PLACEHOLDER_ADDRESS)
    get_settings.cache_clear()

    assert main(["worker"]) == 0
    assert started == ["worker"]
