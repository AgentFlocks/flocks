import { createContext } from 'react';

/**
 * The account menu ends the layout's sidebar. A page that does without the
 * sidebar (the scene manager, which shows every scene on its own cards) gives
 * the menu a place of its own: it passes that element to this callback (null
 * when it goes), and the layout puts the menu there for as long as the page is
 * on screen. Outside the layout there is no callback, and no place to give.
 */
export const LayoutAccountSlotContext = createContext<((element: HTMLElement | null) => void) | null>(null);
