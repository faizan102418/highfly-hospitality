import { useState } from 'react';

export type RevenueDay = { date: string; revenues: Record<string, number>; closed: boolean };

const formatDate = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' });
const compact = new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 });

export default function DashboardRevenueChart({ days, failed }: { days: RevenueDay[]; failed: boolean }) {
  const [chosenDate, setChosenDate] = useState('');
  const [hoverDate, setHoverDate] = useState('');
  const [chosenCurrency, setChosenCurrency] = useState('');
  if (!days.length) return <section className="panel revenue-trend">
    <h2>Posted revenue</h2>
    <p className="muted" role="status">{failed ? 'Revenue trend is temporarily unavailable.' : 'Loading 30-day revenue trend…'}</p>
  </section>;

  const currencies = [...new Set(days.flatMap(day => Object.keys(day.revenues)))].sort();
  const currency = currencies.includes(chosenCurrency) ? chosenCurrency : currencies.includes('PKR') ? 'PKR' : currencies[0] ?? 'PKR';
  const amount = (day: RevenueDay) => day.revenues[currency] ?? 0;
  const formatMoney = (value: number) => `${currency} ${value.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  const max = Math.max(1, ...days.map(amount));
  const magnitude = 10 ** Math.floor(Math.log10(max));
  const top = Math.ceil(max / magnitude) * magnitude;
  const active = days.find(day => day.date === (hoverDate || chosenDate)) ?? days[days.length - 1];
  const index = days.indexOf(active);
  const chosenIndex = days.findIndex(day => day.date === chosenDate);
  const selectedIndex = chosenIndex < 0 ? days.length - 1 : chosenIndex;
  const labels = [0, 7, 14, 21, days.length - 1].filter(position => position < days.length);
  const x = (position: number) => position / Math.max(1, days.length - 1) * 100;
  const y = (value: number) => 100 - value / top * 100;
  const points = days.map((day, position) => `${x(position)},${y(amount(day))}`).join(' ');
  const value = amount(active);

  return <section className="panel revenue-trend">
    <header className="revenue-trend-header">
      <div><h2>Posted revenue</h2><p className="muted">{formatDate.format(new Date(days[0].date))} – {formatDate.format(new Date(days[days.length - 1].date))} · 30 business dates</p></div>
      {currencies.length > 1 && <label>Currency<select value={currency} onChange={event => setChosenCurrency(event.target.value)}>
        {currencies.map(code => <option key={code}>{code}</option>)}
      </select></label>}
    </header>
    <div className="revenue-trend-metrics">
      <div><span>30-day total</span><strong>{formatMoney(days.reduce((sum, day) => sum + amount(day), 0))}</strong></div>
      <div><span>{formatDate.format(new Date(active.date))}</span><strong>{formatMoney(value)}</strong></div>
    </div>
    <div className="revenue-graph">
      <div className="revenue-axis" aria-hidden="true">{[top, top * .75, top * .5, top * .25, 0].map(tick => <span key={tick}>{compact.format(tick)}</span>)}</div>
      <div className="revenue-plot">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label={`Daily posted revenue trend in ${currency}. Use the date selector to inspect individual values.`}
          onPointerMove={event => {
            if (event.pointerType === 'touch') return;
            const bounds = event.currentTarget.getBoundingClientRect();
            const position = Math.round((event.clientX - bounds.left) / bounds.width * (days.length - 1));
            setHoverDate(days[Math.max(0, Math.min(position, days.length - 1))].date);
          }}
          onPointerLeave={() => setHoverDate('')}
        >
          <defs><linearGradient id="dashboard-revenue-fill" x1="0" x2="0" y1="0" y2="1" gradientUnits="objectBoundingBox"><stop stopColor="#177fc4" stopOpacity=".25" /><stop offset="100%" stopColor="#1dc1d5" stopOpacity=".03" /></linearGradient></defs>
          {[0, 25, 50, 75, 100].map(tick => <line key={tick} x1="0" x2="100" y1={tick} y2={tick} className="revenue-gridline" />)}
          <polygon points={`0,100 ${points} 100,100`} fill="url(#dashboard-revenue-fill)" />
          <polyline points={points} className="revenue-series" />
          <line x1={x(index)} x2={x(index)} y1="0" y2="100" className="revenue-cursor" />
        </svg>
        <span className="revenue-marker" aria-hidden="true" style={{ left: `${x(index)}%`, top: `${y(value)}%` }} />
      </div>
      <div className="revenue-dates" aria-hidden="true">{labels.map(position => <span key={position}>{formatDate.format(new Date(days[position].date))}</span>)}</div>
    </div>
    <div className="revenue-date-controls">
      <label className="revenue-date-select">Inspect a date
        <select value={chosenIndex < 0 ? '' : chosenDate} onChange={event => setChosenDate(event.target.value)}>
          <option value="">Latest business date</option>
          {days.map(day => <option key={day.date} value={day.date}>{day.date} · {formatMoney(amount(day))}</option>)}
        </select>
      </label>
      <div className="revenue-date-buttons" aria-label="Browse business dates" role="group">
        <button type="button" className="secondary-button" aria-label="Previous business date" disabled={selectedIndex === 0} onClick={() => setChosenDate(days[selectedIndex - 1].date)}>←</button>
        <button type="button" className="secondary-button" aria-label="Next business date" disabled={selectedIndex === days.length - 1} onClick={() => setChosenDate(days[selectedIndex + 1].date)}>→</button>
      </div>
    </div>
  </section>;
}
