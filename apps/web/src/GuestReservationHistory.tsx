import { useState } from 'react';
import Pagination from './Pagination';
import { useReservationPage, type ReservationRecord } from './useReservationPage';

const PAGE_SIZE = 10;

export default function GuestReservationHistory({ guestId, businessDate, canCheckIn, roomNames, api, onRefresh }: {
  guestId: number;
  businessDate?: string;
  canCheckIn: boolean;
  roomNames: Map<number, string>;
  api: <T>(path: string, options?: RequestInit) => Promise<T>;
  onRefresh: () => Promise<void>;
}) {
  const [page, setPage] = useState(1);
  const [scope, setScope] = useState('active');
  const [pending, setPending] = useState<number | null>(null);
  const [completed, setCompleted] = useState<number[]>([]);
  const [feedback, setFeedback] = useState('');
  const [actionError, setActionError] = useState('');
  const records = useReservationPage(api, new URLSearchParams({ guest_id: String(guestId), scope }).toString(), page, PAGE_SIZE);

  async function checkIn(reservation: ReservationRecord) {
    if (pending !== null || !window.confirm(`Check in reservation #${reservation.id} for ${reservation.guest_name}?`)) return;
    setPending(reservation.id);
    setFeedback('');
    setActionError('');
    try {
      await api(`/api/reservations/${reservation.id}/check-in`, { method: 'POST' });
      setCompleted(previous => [...previous, reservation.id]);
      setFeedback(`Reservation #${reservation.id} checked in.`);
      records.reload();
      try {
        await onRefresh();
      } catch {
        setFeedback(`Reservation #${reservation.id} checked in. The workspace refresh is delayed.`);
      }
    } catch (error) {
      setActionError(error instanceof Error ? error.message : 'Unable to check in the reservation.');
    } finally {
      setPending(null);
    }
  }

  return <div className="guest-history-list">
    <div className="panel-head">
      <h3>Reservations &amp; stays</h3>
      <label>Show reservations
        <select value={scope} onChange={event => { setScope(event.target.value); setPage(1); }}>
          <option value="active">Active</option>
          <option value="history">Past</option>
          <option value="all">All</option>
        </select>
      </label>
    </div>
    {feedback && <p className="notice" role="status">{feedback}</p>}
    {actionError && <p className="notice" role="alert">{actionError}</p>}
    {records.error ? <p className="notice" role="alert">{records.error} <button type="button" className="link-button" onClick={records.reload}>Retry</button></p>
      : records.loading ? <p className="muted" role="status">Loading reservations…</p>
      : records.items.length ? records.items.map(reservation => {
        const status = completed.includes(reservation.id) ? 'checked_in' : reservation.status;
        const eligible = Boolean(businessDate && reservation.check_in <= businessDate && businessDate < reservation.check_out);
        return <div className="guest-history-row" key={reservation.id}>
          <div><strong>Reservation #{reservation.id}</strong>
            <span>{reservation.check_in} → {reservation.check_out}</span>
            <span>{reservation.room_ids.length ? `Rooms: ${reservation.room_ids.map(id => roomNames.get(id) ?? id).join(', ')}` : 'No rooms assigned'}</span>
          </div>
          <div className="desk-actions">
            <b className={`guest-history-status status-${status}`}>{status.replace(/_/g, ' ')}</b>
            {canCheckIn && status === 'reserved' && eligible && <button type="button" className="primary-button small-button" disabled={pending !== null}
              onClick={() => void checkIn(reservation)}>{pending === reservation.id ? 'Checking in…' : 'Check in reservation'}</button>}
          </div>
        </div>;
      }) : <p className="muted">No reservations in this view.</p>}
    <Pagination label="Guest reservation pages" page={page} size={PAGE_SIZE} total={records.total} onChange={setPage} busy={records.loading} />
  </div>;
}
