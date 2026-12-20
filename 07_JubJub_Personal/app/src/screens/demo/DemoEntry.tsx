import type { ReactNode } from 'react';

/** Native apps keep their normal navigation and layout. */
export function DemoEntry({ children }: { children: ReactNode }) {
  return children;
}
