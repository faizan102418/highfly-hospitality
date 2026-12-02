export default function Pagination({ label, page, size, total, onChange, busy = false }: {
  label: string; page: number; size: number; total: number; onChange: (page: number) => void; busy?: boolean;
}) {
  const pages = Math.max(1, Math.ceil(total / size));
  if (!total) return null;
  return <nav className="guest-pagination" aria-label={label}>
    <span>Showing {((page - 1) * size + 1).toLocaleString()}–{Math.min(page * size, total).toLocaleString()} of {total.toLocaleString()}</span>
    <div>
      <button className="secondary-button" type="button" disabled={busy || page <= 1} onClick={() => onChange(page - 1)}>Previous</button>
      <span>Page {page} of {pages}</span>
      <button className="secondary-button" type="button" disabled={busy || page >= pages} onClick={() => onChange(page + 1)}>Next</button>
    </div>
  </nav>;
}
