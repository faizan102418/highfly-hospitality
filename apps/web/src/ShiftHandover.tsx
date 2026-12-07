import { useEffect, useRef, useState } from 'react';

type ShiftCounts = {
  business_date: string;
  arrivals_today: number;
  departures_today: number;
  in_house_guests: number;
  dirty_rooms: number;
  available_rooms: number;
  out_of_order_rooms: number;
};

export default function ShiftHandover({ propertyName, counts }: { propertyName?: string; counts: ShiftCounts }) {
  const [open, setOpen] = useState(false);
  const [notice, setNotice] = useState('');
  const summaryField = useRef<HTMLTextAreaElement>(null);
  const summary = [
    propertyName ? `${propertyName} — Shift handover` : 'Shift handover',
    `Business date: ${counts.business_date}`,
    `Expected arrivals: ${counts.arrivals_today}`,
    `Departures due: ${counts.departures_today}`,
    `Guests in house: ${counts.in_house_guests}`,
    `Rooms to clean: ${counts.dirty_rooms}`,
    `Available rooms: ${counts.available_rooms}`,
    `Rooms out of order: ${counts.out_of_order_rooms}`,
  ].join('\n');

  useEffect(() => {
    if (open) summaryField.current?.focus();
  }, [open]);

  async function copy() {
    try {
      await navigator.clipboard.writeText(summary);
      setNotice('Shift summary copied.');
    } catch {
      summaryField.current?.focus();
      summaryField.current?.select();
      setNotice('Copy the selected text using your device.');
    }
  }

  return <div className="shift-handover">
    <button className="shift-link" type="button" aria-expanded={open} aria-controls="shift-handover-summary"
      onClick={() => { setOpen(value => !value); setNotice(''); }}>{open ? 'Hide handover' : 'Shift handover'}</button>
    {open && <div id="shift-handover-summary">
      <label>Shift summary<textarea ref={summaryField} readOnly rows={8} value={summary} /></label>
      <button className="shift-link" type="button" onClick={() => void copy()}>Copy summary</button>
      <span role="status">{notice}</span>
    </div>}
  </div>;
}
