// Small shared React hooks.
import { useEffect, useState } from 'react';

/** Wall-clock seconds since `startedAt` (epoch ms), ticking at ~10 Hz while mounted. */
export function useElapsedSeconds(startedAt: number): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    setNow(Date.now());
    const id = window.setInterval(() => setNow(Date.now()), 100);
    return () => window.clearInterval(id);
  }, [startedAt]);
  return Math.max(0, (now - startedAt) / 1000);
}
