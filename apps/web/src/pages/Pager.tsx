type PagerProps = {
  offset: number;
  pageSize: number;
  total: number;
  noun: string;
  /** False while the next page loads, so a quick second click cannot skip a page. */
  settled: boolean;
  onOffset: (offset: number) => void;
};

function rangeLabel(offset: number, pageSize: number, total: number, noun: string): string {
  if (total === 0) return `0 ${noun}`;
  return `${offset + 1}–${Math.min(offset + pageSize, total)} of ${total}`;
}

export function Pager({ offset, pageSize, total, noun, settled, onOffset }: PagerProps) {
  return (
    <div className="pager">
      <span>{rangeLabel(offset, pageSize, total, noun)}</span>
      <button
        className="btn"
        type="button"
        disabled={!settled || offset === 0}
        onClick={() => onOffset(Math.max(0, offset - pageSize))}
      >
        Previous
      </button>
      <button
        className="btn"
        type="button"
        disabled={!settled || offset + pageSize >= total}
        onClick={() => onOffset(offset + pageSize)}
      >
        Next
      </button>
    </div>
  );
}
