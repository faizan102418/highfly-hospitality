import React, { useEffect, useRef, useState } from 'react';
import HighFlyLogo from './HighFlyLogo';
import './ui-foundation.css';

export type PMSView = 'Dashboard' | 'Rooms' | 'Guests' | 'Reservations' | 'Front Desk' | 'Housekeeping' | 'Reports' | 'Billing' | 'Backup' | 'Staff';

type Props = {
  user: { username: string; role: string };
  propertyName?: string;
  view: PMSView;
  modules: PMSView[];
  onViewChange: (view: PMSView) => void;
  onLogout: () => void;
  error?: string;
  children: React.ReactNode;
};

const meta: Record<PMSView, { label: string; group: 'Operations' | 'Management'; icon: string }> = {
  Dashboard: { label: 'Overview', group: 'Operations', icon: '▦' },
  'Front Desk': { label: 'Front desk', group: 'Operations', icon: '⇄' },
  Reservations: { label: 'Reservations', group: 'Operations', icon: '▤' },
  Rooms: { label: 'Rooms', group: 'Operations', icon: '▣' },
  Guests: { label: 'Guests', group: 'Operations', icon: '♙' },
  Housekeeping: { label: 'Housekeeping', group: 'Operations', icon: '✓' },
  Billing: { label: 'Guest billing', group: 'Management', icon: '▧' },
  Reports: { label: 'Reports', group: 'Management', icon: '▥' },
  Staff: { label: 'Staff accounts', group: 'Management', icon: '♙' },
  Backup: { label: 'Backup & recovery', group: 'Management', icon: '↥' },
};

export function Brand() {
  return <div className="simple-brand">
    <HighFlyLogo />
    <strong>Hospitality</strong>
  </div>;
}

export default function PMSLayout({ user, propertyName, view, modules, onViewChange, onLogout, error, children }: Props) {
  const [menuOpen, setMenuOpen] = useState(false);
  const menuButton = useRef<HTMLButtonElement>(null);
  const content = useRef<HTMLElement>(null);
  const previousView = useRef(view);

  useEffect(() => {
    if (previousView.current !== view) {
      previousView.current = view;
      window.scrollTo(0, 0);
      content.current?.focus({ preventScroll: true });
      if (window.matchMedia('(prefers-reduced-motion: no-preference)').matches) {
        content.current?.animate(
          [{ opacity: .65, transform: 'translateY(6px)' }, { opacity: 1, transform: 'translateY(0)' }],
          { duration: 180, easing: 'ease-out' },
        );
      }
    }
  }, [view]);

  function navigate(item: PMSView) {
    setMenuOpen(false);
    if (item === view) {
      content.current?.focus();
      return;
    }
    onViewChange(item);
  }

  return <div className="simple-pms">
    <a className="ui-skip-link" href="#main-content">Skip to content</a>
    <aside className="simple-sidebar" onKeyDown={event => {
      if (event.key === 'Escape' && menuOpen) {
        setMenuOpen(false);
        menuButton.current?.focus();
      }
    }}>
      <div className="simple-sidebar-header">
        <Brand />
        <button ref={menuButton} className="ui-menu-toggle" type="button" aria-expanded={menuOpen} aria-controls="hotel-navigation" onClick={() => setMenuOpen(open => !open)}>
          {menuOpen ? 'Close menu' : 'Menu'}
        </button>
      </div>
      {propertyName && <div className="simple-property"><small>Current property</small><strong>{propertyName}</strong></div>}
      <nav id="hotel-navigation" className={menuOpen ? 'is-open' : undefined} aria-label="Hotel modules">
        {(['Operations', 'Management'] as const).map(group => {
          const items = modules.filter(item => meta[item].group === group);
          return items.length > 0 && <div className="simple-nav-group" key={group}>
            <div className="simple-nav-label">{group}</div>
            {items.map(item => <button key={item} type="button" className="simple-nav-item" onClick={() => navigate(item)} aria-current={view === item ? 'page' : undefined}>
              <span className="simple-nav-icon" aria-hidden="true">{meta[item].icon}</span>{meta[item].label}
            </button>)}
          </div>;
        })}
      </nav>
    </aside>
    <div className="simple-main">
      <header className="simple-topbar">
        <h1>{meta[view].label}</h1>
        <div className="simple-account">
          <span className="simple-avatar" aria-hidden="true">{user.username.slice(0, 1).toUpperCase()}</span>
          <div className="ui-account-copy"><strong>{user.username}</strong><small>{user.role.replace(/_/g, ' ')}</small></div>
          <button className="ui-logout" type="button" onClick={onLogout}>Sign out</button>
        </div>
      </header>
      {error && <div className="simple-error" role="alert">{error}</div>}
      <main className="simple-content" id="main-content" tabIndex={-1} ref={content}>{children}</main>
    </div>
  </div>;
}
