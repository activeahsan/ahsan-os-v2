'use client';

import {CircleAlert, RefreshCw} from 'lucide-react';

export default function ErrorBoundary({error, reset}: {error: Error & {digest?: string}; reset: () => void}) {
  return <main className="fatal-boundary"><div><span><CircleAlert /></span><h1>This view hit a recoverable error.</h1><p>{error.message || 'Ahsan OS could not render this view.'}</p><button onClick={reset}><RefreshCw size={15} /> Try again</button></div></main>;
}
