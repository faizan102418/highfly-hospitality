import { useState } from 'react';

const steps = [
  { title: 'Get room 108 ready', detail: 'Housekeeping finished cleaning. Mark the room ready so reception can use it.', action: 'Mark room ready' },
  { title: 'Welcome the guest', detail: 'Amina Khan has arrived. Check her into room 108.', action: 'Check in Amina' },
  { title: 'Settle the guest bill', detail: 'The guest is paying a sample balance of PKR 8,500.', action: 'Record sample payment' },
] as const;

export default function PracticeStay() {
  const [completed, setCompleted] = useState(0);
  const step = steps[completed];
  return <section id="try-it" className="practice-stay" aria-labelledby="practice-title">
    <div>
      <h2 id="practice-title">Try running a stay</h2>
      <p>Follow a guest from room preparation to payment using sample data. No account needed.</p>
      <ol className="practice-steps">
        {steps.map(({ title }, index) => <li key={title} aria-current={completed === index ? 'step' : undefined}>
          {title}{index < completed && <span>Done</span>}
        </li>)}
      </ol>
    </div>
    <div className="practice-panel">
      <dl>
        <div><dt>Room 108</dt><dd>{completed >= 2 ? 'Occupied' : completed >= 1 ? 'Ready' : 'Needs cleaning'}</dd></div>
        <div><dt>Amina Khan</dt><dd>{completed >= 2 ? 'Checked in' : 'Expected'}</dd></div>
        <div><dt>Guest balance</dt><dd>{completed >= 3 ? 'PKR 0 · Paid' : 'PKR 8,500'}</dd></div>
      </dl>
      <div aria-live="polite">
        <h3>{step ? step.title : 'Sample stay complete'}</h3>
        <p>{step ? step.detail : 'The room is occupied and the guest bill is paid.'}</p>
      </div>
      <div className="practice-actions">
        {step ? <button className="product-button" type="button" onClick={() => setCompleted(value => Math.min(value + 1, steps.length))}>{step.action}</button>
          : <a className="product-button" href="#demo">Book a walkthrough</a>}
        <button type="button" className="practice-reset" disabled={completed === 0} onClick={() => setCompleted(0)}>Start over</button>
      </div>
    </div>
  </section>;
}
