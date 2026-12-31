import { createContext, type RefObject } from 'react';

export const PageScroll = createContext<RefObject<HTMLDivElement> | null>(null);
