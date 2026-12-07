import { FooterPanel } from "./FooterPanel";
import { GatePanel } from "./GatePanel";

export function SettingsPage() {
  return (
    <section aria-labelledby="settings-title" className="stack">
      <h1 id="settings-title" className="page-title">
        Settings
      </h1>
      <FooterPanel />
      <GatePanel />
      <p className="page-status">The global pause switch sits in the header on every screen.</p>
    </section>
  );
}
