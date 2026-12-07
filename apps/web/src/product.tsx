import React, { useState } from 'react';
import { createRoot } from 'react-dom/client';
import HighFlyLogo from './HighFlyLogo';
import PracticeStay from './PracticeStay';
import './product.css';

const contactEmail = import.meta.env.VITE_HIGHFLY_DEMO_EMAIL?.trim() || 'm.faizansajid102418@gmail.com';

const workflows = [
  {
    name: 'Front desk',
    description: 'See who is arriving, who is due to leave, and which rooms are ready. Open a booking or start a walk-in check-in from reception.',
    columns: ['Guest', 'Room', 'Status'],
    rows: [['Amina Khan', '204', 'Expected arrival'], ['Omar Ali', '108', 'Due to depart'], ['Sara Malik', '302', 'Checked in']],
  },
  {
    name: 'Housekeeping',
    description: 'Give your team a room list ordered by priority. Mark rooms clean as they are ready and track rooms taken out of service.',
    columns: ['Room', 'Room type', 'Status'],
    rows: [['108', 'Deluxe', 'Needs cleaning'], ['204', 'Standard', 'Ready'], ['301', 'Suite', 'Out of order']],
  },
  {
    name: 'Guest billing',
    description: 'Review charges, deposits, payments, and outstanding balances in the guest bill before checkout.',
    columns: ['Guest', 'Bill', 'Status'],
    rows: [['Amina Khan', '#1048', 'Open'], ['Omar Ali', '#1043', 'Balance due'], ['Sara Malik', '#1039', 'Paid']],
  },
] as const;

function DemoRequest() {
  function openEmail(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const subject = 'Highfly Hospitality demo request';
    const body = [
      'Hello Faizan,',
      '',
      'I would like to see a demo of Highfly Hospitality.',
      '',
      `Name: ${fields.get('name')}`,
      `Property: ${fields.get('property')}`,
      `Number of rooms: ${fields.get('rooms') || 'Not specified'}`,
      `What we want to see: ${fields.get('notes') || 'An overview of the product'}`,
    ].join('\r\n');
    window.location.href = `mailto:${contactEmail}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
  }

  return <section className="demo-section" id="demo" aria-labelledby="demo-title">
    <div>
      <h2 id="demo-title">See how Highfly would work at your hotel.</h2>
      <p>Tell me a little about your property and what you’d like to see. I’ll follow up about a walkthrough and pricing.</p>
      <a className="contact-email" href={`mailto:${contactEmail}`}>{contactEmail}</a>
    </div>
    <form className="demo-form" onSubmit={openEmail}>
      <label>Your name<input name="name" autoComplete="name" required maxLength={120} /></label>
      <label>Hotel or property name<input name="property" autoComplete="organization" required maxLength={160} /></label>
      <label><span>Number of rooms <small>(optional)</small></span><input name="rooms" type="number" min="1" max="10000" /></label>
      <label><span>What would you like to see? <small>(optional)</small></span><textarea name="notes" rows={3} maxLength={500} /></label>
      <button className="product-button" type="submit">Open demo request in email</button>
      <small>Your email app will open with a draft for you to send.</small>
    </form>
  </section>;
}

function ProductPage() {
  const [active, setActive] = useState<number>(0);
  const screen = workflows[active];

  return <>
    <a className="product-skip" href="#content">Skip to content</a>
    <header className="product-header">
      <a className="product-brand" href="/product/"><HighFlyLogo /><span>Hospitality</span></a>
      <nav aria-label="Product navigation">
        <a href="#try-it">Try the demo</a>
        <a href="/">Staff sign-in</a>
        <a className="product-button" href="#demo">Request a demo</a>
      </nav>
    </header>
    <main id="content">
      <section className="product-hero">
        <div>
          <p className="product-eyebrow">For independent hotels and guesthouses</p>
          <h1 className="motion-headline">
            <span><span>Keep your hotel’s</span></span>{' '}
            <span><span>day on track.</span></span>
          </h1>
          <p>Manage reservations, room readiness, check-ins, and guest payments in one workspace your staff can use from a phone or a front-desk computer.</p>
          <div className="product-actions"><a className="product-button" href="#try-it">Try a sample stay</a><a href="#demo">Request a walkthrough</a></div>
        </div>
        <div className="shift-preview">
          <div className="preview-heading"><div><small>Sample hotel workspace</small><h2>Today’s shift</h2></div><span>Overview</span></div>
          <div className="preview-metrics">
            {[['Arrivals expected', '8'], ['Departures due', '5'], ['Rooms to clean', '4'], ['Rooms available', '12']].map(([label, value]) =>
              <div key={label}><span>{label}</span><strong>{value}</strong></div>
            )}
          </div>
          <div className="preview-activity"><strong>Next arrival</strong><span>Amina Khan · Room 204</span><small>Expected today</small></div>
        </div>
      </section>
      <section className="product-workflows" id="workflows" aria-labelledby="workflows-title">
        <div>
          <h2 id="workflows-title">From first booking to final payment</h2>
          <p>Create reservations, see which rooms are ready for arrivals, and keep the guest bill in view through checkout. Managers can review occupancy, payments, and daily closing from the same workspace.</p>
          <div className="workflow-options" role="group" aria-label="Choose a sample workflow">
            {workflows.map((workflow, index) => <button type="button" key={workflow.name} aria-pressed={active === index} onClick={() => setActive(index)}>{workflow.name}</button>)}
          </div>
        </div>
        <div className="workflow-preview" aria-live="polite">
          <div key={active} className="workflow-scene"><div className="workflow-description"><h3>{screen.name}</h3><p>{screen.description}</p></div>
          <table><caption>Example {screen.name.toLowerCase()} records</caption><thead><tr>{screen.columns.map(column => <th key={column} scope="col">{column}</th>)}</tr></thead>
            <tbody>{screen.rows.map(row => <tr key={row[0]}>{row.map((cell, index) => <td key={cell}>{index === 2 ? <span className="preview-status">{cell}</span> : cell}</td>)}</tr>)}</tbody>
          </table></div>
        </div>
      </section>
      <PracticeStay />
      <DemoRequest />
    </main>
    <footer className="product-footer"><span>Highfly Hospitality</span><a href="/">Staff sign-in</a></footer>
  </>;
}

createRoot(document.getElementById('root')!).render(<ProductPage />);
