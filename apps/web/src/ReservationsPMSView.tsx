import React, { useEffect, useMemo, useState } from 'react';
import Pagination from './Pagination';
import { useReservationPage } from './useReservationPage';

type User = { id: number; username: string; role: string };
type Guest = { id: number; full_name: string; phone?: string | null; email?: string | null };
type RoomType = { id: number; name: string; base_rate: number };
type Room = { id: number; number: string; room_type_id: number; status: string };
type Reservation = { id: number; guest_id: number; guest_name: string; check_in: string; check_out: string; status: string; room_ids: number[]; folio_id: number };
type Group = { id: number; code: string; name: string; status: string };
type Stay = { id: number; room_id: number; room_number: string; guest_id: number | null; guest_name: string | null; status: string; check_in: string; check_out: string; agreed_rate: number; discount_percent: number; discount_amount: number; payment_due_policy: string; deposit_required: number; deposit_received: number };
type Occupant = { id: number; stay_id: number; guest_id: number; guest_name: string; role: string; is_primary: boolean; check_in: string; check_out: string; notes?: string | null };
type RateSegment = { id: number; stay_id: number; from_date: string; to_date: string; rate: number; discount_percent: number; discount_amount: number; rate_plan?: string | null; source: string; notes?: string | null };
type DepositTransaction = { id: number; stay_id: number; folio_id?: number | null; transaction_type: string; amount: number; payment_method?: string | null; reference?: string | null; notes?: string | null; created_at: string };
type DepositResponse = { balance: number; transactions: DepositTransaction[] };
type RoomMove = { id: number; stay_id: number; from_room_id: number; to_room_id: number; effective_at: string; reason?: string | null; created_by?: number | null };

type EffectiveSettings = { settings: { check_in_time: string; check_out_time: string; currency?: string }; property_id: number };

type Props = {
  user: User;
  guests: Guest[];
  rooms: Room[];
  roomTypes: RoomType[];
  onRefresh: () => Promise<void>;
  api: <T>(path: string, options?: RequestInit) => Promise<T>;
};

type Allocation = { roomId: number; occupantId: string; rate: string; discountPercent: string; fixedDiscount: string };

type StayDetail = {
  occupants: Occupant[];
  rateSegments: RateSegment[];
  deposits: DepositResponse;
  moves: RoomMove[];
};

const money = (value: number) => Number(value || 0).toFixed(2);
const todayValue = () => new Date().toISOString().slice(0, 10);
const RESERVATION_PAGE_SIZE = 25;


type GuestSearchProps = {
  guests: Guest[];
  value: string;
  onChange: (value: string) => void;
  api: <T>(path: string, options?: RequestInit) => Promise<T>;
  placeholder?: string;
};

export function GuestSearch({ guests, value, onChange, api, placeholder = 'Search guest name or phone' }: GuestSearchProps) {
  const [query, setQuery] = useState('');
  const [matches, setMatches] = useState<Guest[]>([]);
  const [selectedLabel, setSelectedLabel] = useState('');

  useEffect(() => {
    if (!value) {
      setSelectedLabel('');
      return;
    }
    const selected = guests.find(guest => String(guest.id) === value);
    if (selected) setSelectedLabel(`${selected.full_name}${selected.phone ? ` · ${selected.phone}` : ''}`);
  }, [value, guests]);

  useEffect(() => {
    const needle = query.trim();
    if (value || needle.length < 2) {
      setMatches([]);
      return;
    }
    const controller = new AbortController();
    setMatches([]);
    const timer = window.setTimeout(() => {
      api<Guest[]>(`/api/guests?q=${encodeURIComponent(needle)}`, { signal: controller.signal })
        .then(result => { if (!controller.signal.aborted) setMatches(result.slice(0, 20)); })
        .catch(() => { if (!controller.signal.aborted) setMatches([]); });
    }, 250);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [api, query, value]);

  function choose(guest: Guest) {
    onChange(String(guest.id));
    setSelectedLabel(`${guest.full_name}${guest.phone ? ` · ${guest.phone}` : ''}`);
    setQuery('');
    setMatches([]);
  }

  function clear() {
    onChange('');
    setSelectedLabel('');
    setQuery('');
    setMatches([]);
  }

  if (value) {
    return <div style={{ border: '1px solid #dedbd2', padding: 10, borderRadius: 10, display: 'flex', justifyContent: 'space-between', gap: 10, alignItems: 'center', background: '#fbfaf7' }}>
      <span><strong>{selectedLabel || `Guest #${value}`}</strong></span>
      <button type="button" className="link-button" onClick={clear}>Change</button>
    </div>;
  }

  return <div style={{ position: 'relative' }}>
    <input value={query} onChange={event => setQuery(event.target.value)} placeholder={placeholder} autoComplete="off" aria-label={placeholder} />
    {query.trim().length >= 2 && <div className="reservation-list" style={{ marginTop: 8 }}>
      {matches.length ? matches.map(guest => <article key={guest.id}>
        <div><strong>{guest.full_name}</strong><span>{guest.phone || guest.email || 'No contact details'}</span></div>
        <button type="button" className="secondary-button small-button" onClick={() => choose(guest)}>Select</button>
      </article>) : <p className="muted" style={{ margin: 8 }}>No matching guest found.</p>}
    </div>}
  </div>;
}

export default function ReservationsPMSView({ user, guests, rooms, roomTypes, onRefresh, api }: Props) {
  const canOperate = user.role === 'admin' || user.role === 'reception';
  const today = todayValue();
  const [effectiveSettings, setEffectiveSettings] = useState<EffectiveSettings | null>(null);
  useEffect(() => { let active = true; api<EffectiveSettings>('/api/settings/effective').then(value => { if (active) setEffectiveSettings(value); }).catch(() => { if (active) setEffectiveSettings(null); }); return () => { active = false; }; }, [api]);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [reservationSearch, setReservationSearch] = useState('');
  const [reservationStatusFilter, setReservationStatusFilter] = useState('active');
  const [registerPage, setRegisterPage] = useState(1);
  const register = useReservationPage(api, new URLSearchParams({ scope: reservationStatusFilter, q: reservationSearch.trim() }).toString(), registerPage, RESERVATION_PAGE_SIZE);
  const reservations = register.items;
  useEffect(() => {
    if (register.loading || register.error) return;
    const last = Math.max(1, Math.ceil(register.total / RESERVATION_PAGE_SIZE));
    if (registerPage > last) setRegisterPage(last);
  }, [register.loading, register.error, register.total, registerPage]);
  const [checkIn, setCheckIn] = useState(today);
  const [checkOut, setCheckOut] = useState('');
  const [bookingGuest, setBookingGuest] = useState('');
  const [available, setAvailable] = useState<Room[]>([]);
  const [roomTypeFilter, setRoomTypeFilter] = useState('');
  const [availabilityMessage, setAvailabilityMessage] = useState('');
  const [checkingRooms, setCheckingRooms] = useState(false);
  const [allocations, setAllocations] = useState<Allocation[]>([]);
  const [groups, setGroups] = useState<Group[]>([]);
  const [groupId, setGroupId] = useState('');
  const [notes, setNotes] = useState('');
  const [paymentPolicy, setPaymentPolicy] = useState('at_checkout');
  const [deposit, setDeposit] = useState('0');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [stays, setStays] = useState<Stay[]>([]);
  const [details, setDetails] = useState<Record<number, StayDetail>>({});
  const [openStayId, setOpenStayId] = useState<number | null>(null);
  const [newOccupant, setNewOccupant] = useState<Record<number, string>>({});
  const [occupantRole, setOccupantRole] = useState<Record<number, string>>({});
  const [primaryOccupant, setPrimaryOccupant] = useState<Record<number, boolean>>({});
  const [newRate, setNewRate] = useState<Record<number, string>>({});
  const [newRateFrom, setNewRateFrom] = useState<Record<number, string>>({});
  const [newRateTo, setNewRateTo] = useState<Record<number, string>>({});
  const [newRateDiscount, setNewRateDiscount] = useState<Record<number, string>>({});
  const [depositAmount, setDepositAmount] = useState<Record<number, string>>({});
  const [depositType, setDepositType] = useState<Record<number, string>>({});
  const [depositMethod, setDepositMethod] = useState<Record<number, string>>({});
  const [depositReference, setDepositReference] = useState<Record<number, string>>({});
  const [moveTarget, setMoveTarget] = useState<Record<number, string>>({});
  const [moveReason, setMoveReason] = useState<Record<number, string>>({});
  const [splitRooms, setSplitRooms] = useState<number[]>([]);
  const [splitGuest, setSplitGuest] = useState('');
  const typeById = useMemo(() => new Map(roomTypes.map(t => [t.id, t])), [roomTypes]);
  const roomById = useMemo(() => new Map(rooms.map(r => [r.id, r])), [rooms]);
  const selected = selectedId ? reservations.find(r => r.id === selectedId) ?? null : null;
  const nights = Math.max(0, (Date.parse(checkOut) - Date.parse(checkIn)) / 86_400_000) || 0;
  const currency = effectiveSettings?.settings.currency;
  const price = (amount: number) => currency ? `${currency} ${money(amount)}` : money(amount);
  const visibleRooms = available.filter(room => !roomTypeFilter || String(room.room_type_id) === roomTypeFilter);
  const availableTypes = roomTypes.filter(type => available.some(room => room.room_type_id === type.id));
  const selectedBaseTotal = allocations.reduce((total, room) => total + Number(room.rate || 0) * nights, 0);


  async function loadGroups() {
    try { setGroups(await api<Group[]>('/api/groups')); } catch { /* optional */ }
  }

  function resetRoomSelection() {
    setAvailable([]);
    setRoomTypeFilter('');
    setAllocations([]);
    setAvailabilityMessage('');
  }

  async function findAvailable() {
    if (checkingRooms) return;
    resetRoomSelection();
    if (!checkIn || !checkOut || checkOut <= checkIn) {
      setAvailabilityMessage('Choose a check-out date after check-in.');
      return;
    }
    setCheckingRooms(true);
    try {
      const result = await api<{ rooms: Room[] }>(`/api/availability?check_in=${checkIn}&check_out=${checkOut}`);
      setAvailable(result.rooms);
      setAvailabilityMessage(result.rooms.length
        ? `Available rooms: ${result.rooms.length}. Select the rooms to reserve.`
        : 'No rooms available for these dates. Try a different date range.');
      await loadGroups();
    } catch (err) {
      setAvailabilityMessage(err instanceof Error ? err.message : 'Unable to check availability. Try again.');
    } finally {
      setCheckingRooms(false);
    }
  }

  function addRoom(room: Room) {
    if (allocations.some(a => a.roomId === room.id)) { removeRoom(room.id); return; }
    const type = typeById.get(room.room_type_id);
    setAllocations(current => [...current, { roomId: room.id, occupantId: '', rate: String(type?.base_rate ?? 0), discountPercent: '0', fixedDiscount: '0' }]);
  }
  function updateAllocation(roomId: number, patch: Partial<Allocation>) { setAllocations(current => current.map(item => item.roomId === roomId ? { ...item, ...patch } : item)); }
  function removeRoom(roomId: number) { setAllocations(current => current.filter(item => item.roomId !== roomId)); }

  async function createReservation(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true); setMessage('');
    try {
      await api<Reservation>('/api/reservations/workflow', {
        method: 'POST',
        body: JSON.stringify({
          guest_id: Number(bookingGuest),
          check_in: checkIn,
          check_out: checkOut,
          rooms: allocations.map(a => ({ room_id: a.roomId, occupant_guest_id: a.occupantId ? Number(a.occupantId) : Number(bookingGuest), agreed_rate: Number(a.rate || 0), discount_percent: Number(a.discountPercent || 0), fixed_discount: Number(a.fixedDiscount || 0) })),
          group_id: groupId ? Number(groupId) : null,
          notes: notes || null,
          payment_policy: paymentPolicy,
          deposit_received: Number(deposit || 0),
        }),
      });
      setAvailabilityMessage('');
      setMessage(`Reservation created with ${allocations.length} room(s).`);
      setBookingGuest(''); resetRoomSelection(); setGroupId(''); setNotes(''); setDeposit('0');
      register.reload();
      await onRefresh();
    } catch (err) { setMessage(err instanceof Error ? err.message : 'Unable to create reservation'); }
    finally { setBusy(false); }
  }

  async function loadStayDetails(stayId: number) {
    try {
      const [occupants, rateSegments, deposits, moves] = await Promise.all([
        api<Occupant[]>(`/api/stays/${stayId}/occupants`),
        api<RateSegment[]>(`/api/stays/${stayId}/rate-segments`),
        api<DepositResponse>(`/api/stays/${stayId}/deposits`),
        api<RoomMove[]>(`/api/stays/${stayId}/moves`),
      ]);
      setDetails(current => ({ ...current, [stayId]: { occupants, rateSegments, deposits, moves } }));
      setOpenStayId(stayId);
    } catch (err) { setMessage(err instanceof Error ? err.message : 'Unable to load stay details'); }
  }

  async function openReservation(reservation: Reservation) {
    setSelectedId(reservation.id); setMessage(''); setSplitRooms([]); setSplitGuest('');
    try {
      const result = await api<Stay[]>(`/api/reservations/${reservation.id}/stays`);
      setStays(result);
      setDetails({});
      if (result[0]) await loadStayDetails(result[0].id);
    } catch (err) { setMessage(err instanceof Error ? err.message : 'Unable to load stay details'); }
  }

  async function refreshStay(stayId: number) {
    await loadStayDetails(stayId);
    register.reload();
    await onRefresh();
    if (selected) {
      try { setStays(await api<Stay[]>(`/api/reservations/${selected.id}/stays`)); } catch { /* refresh is best effort */ }
    }
  }

  async function addOccupant(stay: Stay) {
    const guestId = Number(newOccupant[stay.id] || 0);
    if (!guestId) return setMessage('Select a guest to add as an occupant.');
    setBusy(true); setMessage('');
    try {
      await api(`/api/stays/${stay.id}/occupants`, { method: 'POST', body: JSON.stringify({ guest_id: guestId, role: occupantRole[stay.id] || 'occupant', is_primary: Boolean(primaryOccupant[stay.id]), notes: null }) });
      setMessage(`Occupant added to room ${stay.room_number}.`);
      setNewOccupant(current => ({ ...current, [stay.id]: '' }));
      setPrimaryOccupant(current => ({ ...current, [stay.id]: false }));
      await refreshStay(stay.id);
    } catch (err) { setMessage(err instanceof Error ? err.message : 'Unable to add occupant'); }
    finally { setBusy(false); }
  }

  async function addRateSegment(stay: Stay) {
    const from = newRateFrom[stay.id] || '';
    const to = newRateTo[stay.id] || '';
    const rate = Number(newRate[stay.id] || 0);
    const discountPercent = Number(newRateDiscount[stay.id] || 0);
    if (!from || !to || !rate || to <= from) return setMessage('Enter a valid rate segment date range and rate.');
    setBusy(true); setMessage('');
    try {
      await api(`/api/stays/${stay.id}/rate-segments`, { method: 'POST', body: JSON.stringify({ from_date: from, to_date: to, rate, discount_percent: discountPercent, discount_amount: 0, source: 'front_desk', notes: null }) });
      setMessage(`Rate segment added for room ${stay.room_number}.`);
      setNewRate(current => ({ ...current, [stay.id]: '' }));
      setNewRateFrom(current => ({ ...current, [stay.id]: '' }));
      setNewRateTo(current => ({ ...current, [stay.id]: '' }));
      setNewRateDiscount(current => ({ ...current, [stay.id]: '0' }));
      await refreshStay(stay.id);
    } catch (err) { setMessage(err instanceof Error ? err.message : 'Unable to add rate segment'); }
    finally { setBusy(false); }
  }

  async function addDeposit(stay: Stay) {
    const amount = Number(depositAmount[stay.id] || 0);
    if (!amount) return setMessage('Enter a deposit amount.');
    setBusy(true); setMessage('');
    try {
      await api(`/api/stays/${stay.id}/deposits`, { method: 'POST', body: JSON.stringify({ transaction_type: depositType[stay.id] || 'received', amount, payment_method: depositMethod[stay.id] || 'cash', reference: depositReference[stay.id] || null, notes: null }) });
      setMessage(`Deposit ${depositType[stay.id] || 'received'} recorded for room ${stay.room_number}.`);
      setDepositAmount(current => ({ ...current, [stay.id]: '' }));
      setDepositReference(current => ({ ...current, [stay.id]: '' }));
      await refreshStay(stay.id);
    } catch (err) { setMessage(err instanceof Error ? err.message : 'Unable to record deposit'); }
    finally { setBusy(false); }
  }

  async function moveRoom(stay: Stay) {
    const target = Number(moveTarget[stay.id] || 0);
    if (!target) return setMessage('Select a destination room.');
    setBusy(true); setMessage('');
    try {
      await api(`/api/stays/${stay.id}/move`, { method: 'POST', body: JSON.stringify({ to_room_id: target, reason: moveReason[stay.id] || null }) });
      setMessage(`Room move completed: ${stay.room_number} → ${roomById.get(target)?.number ?? target}.`);
      setMoveTarget(current => ({ ...current, [stay.id]: '' }));
      setMoveReason(current => ({ ...current, [stay.id]: '' }));
      await refreshStay(stay.id);
    } catch (err) { setMessage(err instanceof Error ? err.message : 'Unable to move room'); }
    finally { setBusy(false); }
  }

  async function splitReservation() {
    if (!selected || splitRooms.length === 0 || splitRooms.length === selected.room_ids.length) return setMessage('Select one or more rooms while leaving at least one room on the original reservation.');
    setBusy(true); setMessage('');
    try {
      const result = await api<{ new_reservation_id: number }>(`/api/reservations/${selected.id}/split`, { method: 'POST', body: JSON.stringify({ room_ids: splitRooms, new_guest_id: splitGuest ? Number(splitGuest) : null, reason: 'Split from reception workstation' }) });
      setMessage(`Reservation split. New reservation #${result.new_reservation_id} created.`);
      setSplitRooms([]); setSplitGuest('');
      register.reload();
      await onRefresh();
      const refreshed = reservations.find(r => r.id === selected.id);
      if (refreshed) await openReservation(refreshed);
    } catch (err) { setMessage(err instanceof Error ? err.message : 'Unable to split reservation'); }
    finally { setBusy(false); }
  }

  async function cancelReservation() {
    if (!selected) return;
    setBusy(true);
    try { await api(`/api/reservations/${selected.id}/cancel`, { method: 'POST', body: JSON.stringify({ reason: 'Cancelled from reservations register' }) }); setMessage(`Reservation #${selected.id} cancelled.`); setSelectedId(null); register.reload();
      await onRefresh(); }
    catch (err) { setMessage(err instanceof Error ? err.message : 'Unable to cancel reservation'); }
    finally { setBusy(false); }
  }

  async function noShowReservation() {
    if (!selected) return;
    setBusy(true);
    try { await api(`/api/reservations/${selected.id}/no-show`, { method: 'POST', body: JSON.stringify({ reason: 'Marked no-show from reservations register' }) }); setMessage(`Reservation #${selected.id} marked no-show.`); setSelectedId(null); register.reload();
      await onRefresh(); }
    catch (err) { setMessage(err instanceof Error ? err.message : 'Unable to mark no-show'); }
    finally { setBusy(false); }
  }

  async function extendSelected() {
    if (!selected) return;
    const newDate = window.prompt('New check-out date (YYYY-MM-DD)', selected.check_out);
    if (!newDate) return;
    setBusy(true);
    try { await api(`/api/reservations/${selected.id}/extend`, { method: 'POST', body: JSON.stringify({ new_check_out: newDate }) }); setMessage(`Reservation #${selected.id} extended to ${newDate}.`); await openReservation({ ...selected, check_out: newDate }); register.reload();
      await onRefresh(); }
    catch (err) { setMessage(err instanceof Error ? err.message : 'Unable to extend reservation'); }
    finally { setBusy(false); }
  }

  const operationalStays = stays.length > 0 ? stays : [];
  return <section className="page">
    <div className="page-heading">
      <div><h2>Manage bookings</h2>{effectiveSettings && <small className="muted">Check-in from {effectiveSettings.settings.check_in_time} · Check-out by {effectiveSettings.settings.check_out_time}</small>}</div>
      {canOperate && <button type="button" className="primary-button" onClick={() => document.getElementById('new-reservation')?.focus()}>New reservation</button>}
    </div>
    {message && <p className="notice" role="status">{message}</p>}
    <div className="workspace reservation-workspace">
      <div className="panel">
        <div className="panel-head"><div><h2>Reservation register</h2><span>{register.total} matching reservations</span></div></div>
        <div className="reservation-search-bar reservation-search-bar-enhanced">
          <input aria-label="Search reservations" maxLength={160} placeholder="Search guest, room, reservation #, or date" value={reservationSearch} onChange={e => { setReservationSearch(e.target.value); setRegisterPage(1); setSelectedId(null); }} style={{ flex: 1 }} />
          <select aria-label="Filter by reservation status" value={reservationStatusFilter} onChange={event => {
            setReservationStatusFilter(event.target.value);
            setRegisterPage(1);
            setSelectedId(null);
          }}>
            <option value="active">Active reservations</option>
            <option value="history">Past reservations</option>
            <option value="no_show">No-shows</option>
            <option value="all">All statuses</option>
          </select>
          {reservationSearch && <button type="button" className="secondary-button small-button" onClick={() => { setReservationSearch(''); setRegisterPage(1); setSelectedId(null); }}>Clear</button>}
        </div>
        <div className="reservation-list">
          {register.error ? <p className="notice" role="alert">{register.error} <button className="link-button" type="button" onClick={register.reload}>Retry</button></p>
          : register.loading ? <p className="muted" role="status">Loading reservations…</p>
          : reservations.length ? reservations.map(r => <button key={r.id} type="button" className="reservation-row" aria-expanded={selectedId === r.id} onClick={() => {
            if (selectedId === r.id) setSelectedId(null);
            else void openReservation(r);
          }}>
            <span><strong>{r.guest_name} · #{r.id}</strong><small>{r.check_in} → {r.check_out} · Rooms {r.room_ids.map(id => roomById.get(id)?.number ?? id).join(', ') || 'unassigned'}</small></span>
            <span className={`reservation-status status-${r.status}`}>{r.status.replace(/_/g, ' ')}</span>
          </button>) : <p className="muted">No reservations match these filters.</p>}
        </div>

        <Pagination label="Reservation register pages" page={registerPage} size={RESERVATION_PAGE_SIZE} total={register.total}
          onChange={page => { setSelectedId(null); setRegisterPage(page); }} busy={register.loading} />

        {selected && <div className="panel reservation-detail-panel">
          <div className="panel-head"><div><p className="muted" style={{ margin: 0 }}>Stay operations</p><h2>Reservation #{selected.id}</h2></div><span className={`reservation-status status-${selected.status}`}>{selected.status.replace(/_/g, ' ')}</span></div>
          <p><strong>{selected.guest_name}</strong> · {selected.check_in} → {selected.check_out}</p>

          {canOperate && selected.status === 'reserved' && <section style={{ padding: 14, borderRadius: 14, background: '#f4f1ea', marginBottom: 14 }}>
            <div className="panel-head" style={{ marginBottom: 10 }}><div><strong>Reservation split</strong><small className="muted" style={{ display: 'block' }}>Move selected rooms into a new reservation</small></div></div>
            <div className="reservation-list" style={{ marginTop: 0 }}>
              {selected.room_ids.map(roomId => <label key={roomId} style={{ display: 'flex', alignItems: 'center', gap: 8, padding: 10, borderRadius: 10, background: 'white' }}>
                <input type="checkbox" checked={splitRooms.includes(roomId)} onChange={e => setSplitRooms(current => e.target.checked ? [...current, roomId] : current.filter(id => id !== roomId))} />
                <span>Room {roomById.get(roomId)?.number ?? roomId}</span>
              </label>)}
            </div>
            <div className="two-col" style={{ marginTop: 10 }}>
              <label>New reservation guest<GuestSearch guests={guests} value={splitGuest} onChange={setSplitGuest} api={api} placeholder="Search guest name or phone" /></label>
              <div style={{ display: 'flex', alignItems: 'end' }}><button type="button" className="secondary-button" disabled={busy || !splitRooms.length} onClick={() => void splitReservation()}>Split selected rooms</button></div>
            </div>
          </section>}

          <div className="reservation-list">
            {operationalStays.length ? operationalStays.map(stay => {
              const detail = details[stay.id];
              const availableDestinations = rooms.filter(r => r.status === 'available' && r.id !== stay.room_id);
              const open = openStayId === stay.id;
              return <article className={`reservation-stay-card ${open ? 'open' : ''}`} key={stay.id}>
                <div className="panel-head stay-card-head"><div><strong>Room {stay.room_number}</strong><span>{stay.check_in} → {stay.check_out}</span></div><div><span className={`reservation-status status-${stay.status}`}>{stay.status.replace(/_/g, ' ')}</span><b>{money(Number(stay.agreed_rate))} / night</b></div></div>
                <div className="two-col">
                  <div><small className="muted">Booking guest</small><div><strong>{stay.guest_name || 'Unassigned'}</strong></div></div>
                  <div><small className="muted">Payment</small><div>{stay.payment_due_policy} · deposit {money(Number(stay.deposit_received))} / {money(Number(stay.deposit_required))}</div></div>
                </div>
                <div className="desk-actions" style={{ marginTop: 10 }}><button type="button" className="secondary-button small-button" onClick={() => void loadStayDetails(stay.id)}>{open ? 'Refresh stay' : 'Manage stay'}</button>{canOperate && stay.status === 'checked_in' && <button type="button" className="primary-button small-button" onClick={() => setMoveTarget(current => ({ ...current, [stay.id]: '' }))}>Room move</button>}</div>

                {open && detail && <div style={{ marginTop: 14, display: 'grid', gap: 12 }}>
                  <section style={{ padding: 12, borderRadius: 12, background: '#f4f1ea' }}>
                    <div className="panel-head" style={{ marginBottom: 8 }}><strong>Occupants & room sharing</strong><span>{detail.occupants.length} occupant(s)</span></div>
                    {detail.occupants.length ? <div className="reservation-list" style={{ marginTop: 0 }}>{detail.occupants.map(o => <article key={o.id}><div><strong>{o.guest_name}</strong><span>{o.role} · {o.check_in} → {o.check_out}</span></div><small>{o.is_primary ? 'Primary' : 'Occupant'}</small></article>)}</div> : <p className="muted">No occupant records yet.</p>}
                    {canOperate && <div className="two-col" style={{ marginTop: 10 }}><label>Add occupant<select value={newOccupant[stay.id] || ''} onChange={e => setNewOccupant(current => ({ ...current, [stay.id]: e.target.value }))}><option value="">Select guest</option>{guests.map(g => <option key={g.id} value={g.id}>{g.full_name}</option>)}</select></label><label>Role<input value={occupantRole[stay.id] || 'occupant'} onChange={e => setOccupantRole(current => ({ ...current, [stay.id]: e.target.value }))} placeholder="occupant, child, driver…" /></label></div>}
                    {canOperate && <div className="desk-actions" style={{ marginTop: 8 }}><label style={{ display: 'flex', alignItems: 'center', gap: 7 }}><input type="checkbox" checked={Boolean(primaryOccupant[stay.id])} onChange={e => setPrimaryOccupant(current => ({ ...current, [stay.id]: e.target.checked }))} /> Make primary occupant</label><button type="button" className="secondary-button small-button" disabled={busy || !newOccupant[stay.id]} onClick={() => void addOccupant(stay)}>Add occupant</button></div>}
                  </section>

                  <section style={{ padding: 12, borderRadius: 12, background: '#f4f1ea' }}>
                    <div className="panel-head" style={{ marginBottom: 8 }}><strong>Rate schedule</strong><span>{detail.rateSegments.length} segment(s)</span></div>
                    {detail.rateSegments.length ? <div className="reservation-list" style={{ marginTop: 0 }}>{detail.rateSegments.map(s => <article key={s.id}><div><strong>{s.from_date} → {s.to_date}</strong><span>{money(Number(s.rate))} · {Number(s.discount_percent)}% discount · net {money(Number(s.rate) - Number(s.discount_amount))}</span></div><small>{s.rate_plan || s.source}</small></article>)}</div> : <p className="muted">No rate segments.</p>}
                    {canOperate && <><div className="two-col" style={{ marginTop: 10 }}><label>From<input type="date" value={newRateFrom[stay.id] || ''} min={stay.check_in} max={stay.check_out} onChange={e => setNewRateFrom(current => ({ ...current, [stay.id]: e.target.value }))} /></label><label>To<input type="date" value={newRateTo[stay.id] || ''} min={stay.check_in} max={stay.check_out} onChange={e => setNewRateTo(current => ({ ...current, [stay.id]: e.target.value }))} /></label></div><div className="two-col"><label>Nightly rate<input type="number" min="0" step="0.01" value={newRate[stay.id] || ''} onChange={e => setNewRate(current => ({ ...current, [stay.id]: e.target.value }))} /></label><label>Discount %<input type="number" min="0" max="100" step="0.01" value={newRateDiscount[stay.id] || '0'} onChange={e => setNewRateDiscount(current => ({ ...current, [stay.id]: e.target.value }))} /></label></div><button type="button" className="secondary-button small-button" disabled={busy} onClick={() => void addRateSegment(stay)}>Add rate segment</button></>}
                  </section>

                  <section style={{ padding: 12, borderRadius: 12, background: '#f4f1ea' }}>
                    <div className="panel-head" style={{ marginBottom: 8 }}><strong>Deposits</strong><span>Balance {money(Number(detail.deposits.balance))}</span></div>
                    {detail.deposits.transactions.length ? <div className="reservation-list" style={{ marginTop: 0 }}>{detail.deposits.transactions.map(t => <article key={t.id}><div><strong>{t.transaction_type} · {money(Number(t.amount))}</strong><span>{t.payment_method || '—'}{t.reference ? ` · ${t.reference}` : ''}</span></div><small>{new Date(t.created_at).toLocaleString()}</small></article>)}</div> : <p className="muted">No deposit transactions.</p>}
                    {canOperate && <><div className="two-col" style={{ marginTop: 10 }}><label>Transaction<select value={depositType[stay.id] || 'received'} onChange={e => setDepositType(current => ({ ...current, [stay.id]: e.target.value }))}><option value="received">Receive</option><option value="applied">Apply</option><option value="refunded">Refund</option><option value="adjusted">Adjust</option></select></label><label>Amount<input type="number" min="0.01" step="0.01" value={depositAmount[stay.id] || ''} onChange={e => setDepositAmount(current => ({ ...current, [stay.id]: e.target.value }))} /></label></div><div className="two-col"><label>Payment method<select value={depositMethod[stay.id] || 'cash'} onChange={e => setDepositMethod(current => ({ ...current, [stay.id]: e.target.value }))}><option value="cash">Cash</option><option value="card">Card</option><option value="bank_transfer">Bank transfer</option><option value="other">Other</option></select></label><label>Reference<input value={depositReference[stay.id] || ''} onChange={e => setDepositReference(current => ({ ...current, [stay.id]: e.target.value }))} placeholder="Receipt / transfer reference" /></label></div><button type="button" className="secondary-button small-button" disabled={busy} onClick={() => void addDeposit(stay)}>Record deposit transaction</button></>}
                  </section>

                  <section style={{ padding: 12, borderRadius: 12, background: '#f4f1ea' }}>
                    <div className="panel-head" style={{ marginBottom: 8 }}><strong>Room moves</strong><span>{detail.moves.length} recorded</span></div>
                    {detail.moves.length ? <div className="reservation-list" style={{ marginTop: 0 }}>{detail.moves.map(m => <article key={m.id}><div><strong>{roomById.get(m.from_room_id)?.number ?? m.from_room_id} → {roomById.get(m.to_room_id)?.number ?? m.to_room_id}</strong><span>{m.reason || 'No reason recorded'}</span></div><small>{new Date(m.effective_at).toLocaleString()}</small></article>)}</div> : <p className="muted">No room moves recorded.</p>}
                    {canOperate && stay.status === 'checked_in' && <><div className="two-col" style={{ marginTop: 10 }}><label>Destination room<select value={moveTarget[stay.id] || ''} onChange={e => setMoveTarget(current => ({ ...current, [stay.id]: e.target.value }))}><option value="">Select available room</option>{availableDestinations.map(r => <option key={r.id} value={r.id}>{r.number}</option>)}</select></label><label>Reason<input value={moveReason[stay.id] || ''} onChange={e => setMoveReason(current => ({ ...current, [stay.id]: e.target.value }))} placeholder="Upgrade, maintenance, guest request…" /></label></div><button type="button" className="secondary-button small-button" disabled={busy || !moveTarget[stay.id]} onClick={() => void moveRoom(stay)}>Confirm room move</button></>}
                  </section>
                </div>}
              </article>;
            }) : <p className="muted">No stay detail available.</p>}
          </div>

          {canOperate && <div className="desk-actions" style={{ marginTop: 14 }}>{selected.status === 'reserved' && <><button className="secondary-button small-button" disabled={busy} onClick={cancelReservation}>Cancel</button><button className="secondary-button small-button" disabled={busy || selected.check_in > today} onClick={noShowReservation}>No-show</button></>}{selected.status === 'checked_in' && <button className="primary-button small-button" disabled={busy} onClick={extendSelected}>Extend stay</button>}</div>}
        </div>}
      </div>

      {canOperate && <form id="new-reservation" tabIndex={-1} className="panel form-panel" onSubmit={createReservation}>
        <div className="panel-head"><h2>New reservation</h2></div>
        <fieldset className="booking-section">
          <legend>Stay dates</legend>
          <div className="two-col">
            <label>Check-in<input type="date" value={checkIn} onChange={e => { setCheckIn(e.target.value); resetRoomSelection(); }} disabled={checkingRooms || busy} required /></label>
            <label>Check-out<input type="date" value={checkOut} onChange={e => { setCheckOut(e.target.value); resetRoomSelection(); }} disabled={checkingRooms || busy} required /></label>
          </div>
          <button type="button" className="secondary-button" onClick={findAvailable} disabled={checkingRooms || busy}>{checkingRooms ? 'Checking rooms…' : 'Find available rooms'}</button>
          <div className="availability-feedback" role="status">{availabilityMessage}</div>
        </fieldset>
        {available.length > 0 && <fieldset className="booking-section">
          <legend>Compare and select rooms</legend>
          <label>Room type<select value={roomTypeFilter} onChange={e => setRoomTypeFilter(e.target.value)}>
            <option value="">All room types</option>
            {availableTypes.map(type => <option key={type.id} value={type.id}>{type.name}</option>)}
          </select></label>
          <div className="availability-picker">{visibleRooms.map(room => {
            const type = typeById.get(room.room_type_id);
            const isSelected = allocations.some(item => item.roomId === room.id);
            return <button type="button" key={room.id} aria-pressed={isSelected} className={isSelected ? 'selected' : ''} disabled={busy} onClick={() => addRoom(room)}>
              <strong>Room {room.number} · {type?.name ?? 'Room'}</strong>
              {type && <><span>{price(Number(type.base_rate))} per night</span><span>{price(Number(type.base_rate) * nights)} for {nights} {nights === 1 ? 'night' : 'nights'}</span></>}
              <span>{isSelected ? 'Selected' : 'Select room'}</span>
            </button>;
          })}</div>
        </fieldset>}
        <fieldset className="booking-section" disabled={busy}>
          <legend>Guest and payment details</legend>
          <label>Booking guest<GuestSearch guests={guests} value={bookingGuest} onChange={setBookingGuest} api={api} placeholder="Search guest name or phone" /></label>
        {allocations.length > 0 && <div className="reservation-list">{allocations.map(a => { const room = roomById.get(a.roomId); return <article key={a.roomId}><div style={{ width: '100%' }}><div style={{ display: 'flex', justifyContent: 'space-between', gap: 8 }}><strong>Room {room?.number ?? available.find(item => item.id === a.roomId)?.number ?? a.roomId}</strong><button type="button" className="link-button" onClick={() => removeRoom(a.roomId)}>Remove</button></div><div className="two-col" style={{ marginTop: 8 }}><label>Occupant (optional)<GuestSearch guests={guests} value={a.occupantId} onChange={value => updateAllocation(a.roomId, { occupantId: value })} api={api} placeholder="Defaults to booking guest" /></label><label>Nightly rate<input type="number" min="0" step="0.01" value={a.rate} onChange={e => updateAllocation(a.roomId, { rate: e.target.value })} /></label></div><div className="two-col"><label>Discount %<input type="number" min="0" max="100" step="0.01" value={a.discountPercent} onChange={e => updateAllocation(a.roomId, { discountPercent: e.target.value })} /></label><label>Fixed discount<input type="number" min="0" step="0.01" value={a.fixedDiscount} onChange={e => updateAllocation(a.roomId, { fixedDiscount: e.target.value })} /></label></div><div className="muted" style={{ marginTop: 8, fontSize: 13 }}>{(() => { const gross = Number(a.rate || 0); const pct = Math.min(gross, gross * Number(a.discountPercent || 0) / 100); const fixed = Math.max(0, Number(a.fixedDiscount || 0)); const totalDiscount = Math.min(gross, pct + fixed); return <>Discount: {money(pct)} + {money(fixed)} = {money(totalDiscount)} · Net: {money(gross - totalDiscount)}</>; })()}</div></div></article>; })}</div>}
        <div className="two-col"><label>Payment policy<select value={paymentPolicy} onChange={e => setPaymentPolicy(e.target.value)}><option value="at_booking">At booking</option><option value="at_checkin">At check-in</option><option value="at_checkout">At check-out</option><option value="partial">Partial / staged</option></select></label><label>Deposit received<input type="number" min="0" step="0.01" value={deposit} onChange={e => setDeposit(e.target.value)} /></label></div>
        <label>Group / organizer<select value={groupId} onChange={e => setGroupId(e.target.value)} onFocus={loadGroups}><option value="">No group</option>{groups.map(g => <option key={g.id} value={g.id}>{g.code} · {g.name}</option>)}</select></label>
        <label>Notes<textarea value={notes} onChange={e => setNotes(e.target.value)} rows={2} placeholder="Company, organizer, special instructions, room-sharing notes…" /></label>
        </fieldset>
        {allocations.length > 0 && <div className="booking-estimate" aria-live="polite">
          <strong>{price(selectedBaseTotal)}</strong>
          <span>Room subtotal before discounts and taxes · {allocations.length} {allocations.length === 1 ? 'room' : 'rooms'} · {nights} {nights === 1 ? 'night' : 'nights'}</span>
        </div>}
        <button className="primary-button" disabled={busy || !bookingGuest || !checkOut || !allocations.length || checkOut <= checkIn}>{busy ? 'Saving…' : `Create reservation · ${allocations.length} room${allocations.length === 1 ? '' : 's'}`}</button>
      </form>}
    </div>
  </section>;
}
