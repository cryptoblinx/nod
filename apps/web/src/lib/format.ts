const DATE_TIME = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "medium" });

export function formatDateTime(iso: string): string {
  return DATE_TIME.format(new Date(iso));
}

const USD = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });

export function formatUsd(amount: number): string {
  return USD.format(amount);
}

const USD_CENTS = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });

/** For costs, where cents matter (a cost per lead is a few cents). */
export function formatUsdCents(amount: number): string {
  return USD_CENTS.format(amount);
}

/** A rate as a share (0 to 1) shown as a percent with one decimal. */
export function formatPercent(rate: number): string {
  return `${(rate * 100).toFixed(1)}%`;
}
