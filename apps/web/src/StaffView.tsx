import { useEffect, useState, type FormEvent } from 'react';

type Staff = { id: number; username: string; role: 'reception' | 'housekeeping'; disabled: boolean };
type Api = <T>(path: string, options?: RequestInit) => Promise<T>;

export default function StaffView({ api }: { api: Api }) {
  const [staff, setStaff] = useState<Staff[]>([]);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [role, setRole] = useState<Staff['role']>('reception');
  const [resetId, setResetId] = useState<number | null>(null);
  const [newPassword, setNewPassword] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    api<Staff[]>('/api/staff', { signal: controller.signal })
      .then(rows => { if (!controller.signal.aborted) setStaff(rows); })
      .catch(err => { if (!controller.signal.aborted) setError(err instanceof Error ? err.message : 'Unable to load staff accounts.'); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [api]);

  async function save(path: string, method: 'POST' | 'PATCH', body: object, feedback: string) {
    if (busy) return false;
    setBusy(true); setNotice(''); setError('');
    try {
      const account = await api<Staff>(path, { method, body: JSON.stringify(body) });
      setStaff(rows => [...rows.filter(row => row.id !== account.id), account].sort((a, b) => a.username.localeCompare(b.username)));
      setNotice(feedback);
      return true;
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to save the staff account.');
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function create(event: FormEvent) {
    event.preventDefault();
    if (await save('/api/staff', 'POST', { username, password, role }, 'Staff account created.')) {
      setUsername(''); setPassword('');
    }
  }

  return <section className="page">
    {notice && <p className="notice" role="status">{notice}</p>}
    {error && <p className="notice" role="alert">{error}</p>}
    <div className="workspace reservation-workspace">
      <section className="panel">
        <div className="panel-head"><h2>Staff accounts</h2></div>
        {loading ? <p role="status">Loading staff accounts…</p> : staff.length ? staff.map(account => (
          <div className="guest-history-row" key={account.id}>
            <div><strong>{account.username}</strong><span>{account.role} · {account.disabled ? 'Disabled' : 'Active'}</span></div>
            <div className="desk-actions">
              <button type="button" className="secondary-button" disabled={busy} onClick={() => { setResetId(account.id); setNewPassword(''); }}>Reset password</button>
              <button type="button" className="secondary-button" disabled={busy} onClick={() => {
                if (account.disabled || window.confirm(`Disable ${account.username} and end their sessions?`)) {
                  void save(`/api/staff/${account.id}`, 'PATCH', { disabled: !account.disabled }, account.disabled ? 'Staff account enabled.' : 'Staff account disabled.');
                }
              }}>{account.disabled ? 'Enable' : 'Disable'}</button>
            </div>
          </div>
        )) : <p className="muted">No staff accounts for this property.</p>}
        {resetId !== null && <form className="form-panel" onSubmit={async event => {
          event.preventDefault();
          if (await save(`/api/staff/${resetId}`, 'PATCH', { password: newPassword }, 'Password reset. Previous sessions have ended.')) {
            setResetId(null); setNewPassword('');
          }
        }}>
          <label>New password for {staff.find(row => row.id === resetId)?.username}
            <input type="password" autoComplete="new-password" minLength={12} maxLength={128} value={newPassword} onChange={event => setNewPassword(event.target.value)} required />
          </label>
          <div className="desk-actions">
            <button className="primary-button" disabled={busy}>Save new password</button>
            <button type="button" className="secondary-button" onClick={() => { setResetId(null); setNewPassword(''); }}>Cancel</button>
          </div>
        </form>}
      </section>
      <form className="panel form-panel" onSubmit={create}>
        <div className="panel-head"><h2>Add staff member</h2></div>
        <label>Username<input value={username} onChange={event => setUsername(event.target.value)} pattern="[A-Za-z0-9_.\-]{3,80}" autoComplete="off" required /></label>
        <label>Password<input type="password" value={password} onChange={event => setPassword(event.target.value)} autoComplete="new-password" minLength={12} maxLength={128} required /></label>
        <label>Role<select value={role} onChange={event => setRole(event.target.value === 'housekeeping' ? 'housekeeping' : 'reception')}>
          <option value="reception">Reception</option><option value="housekeeping">Housekeeping</option>
        </select></label>
        <button className="primary-button" disabled={busy}>Create staff account</button>
      </form>
    </div>
  </section>;
}
