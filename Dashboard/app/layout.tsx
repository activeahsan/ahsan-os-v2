import type {Metadata} from 'next';
import './globals.css';
import './command-center.css';
import './refinements.css';

export const metadata: Metadata = {
  title: 'Ahsan OS V2 — Command Center',
  description: 'A private, evidence-driven command center for work, health, learning, business, and CA studies.',
  icons: {icon: '/favicon.svg', shortcut: '/favicon.svg'},
};

export default function RootLayout({children}: {children: React.ReactNode}) {
  return <html lang="en" className="dark"><body>{children}</body></html>;
}
