/** 组卷篮状态管理：跨页面勾选错题、顺序调整与持久化 */

import { create } from "zustand";

export interface BasketQuestion {
  id: number;
  subject: string;
  question_type: string;
  stem_text: string;
  wrong_count: number;
  tags: string[];
}

interface BasketState {
  items: BasketQuestion[];
  addItem: (item: BasketQuestion) => void;
  addMany: (items: BasketQuestion[]) => void;
  removeItem: (id: number) => void;
  moveItem: (index: number, direction: "up" | "down") => void;
  hasItem: (id: number) => boolean;
  clear: () => void;
}

const STORAGE_KEY = "ocr_wrongbook_basket";

function loadBasket(): BasketQuestion[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    return raw ? (JSON.parse(raw) as BasketQuestion[]) : [];
  } catch {
    return [];
  }
}

function persist(items: BasketQuestion[]): void {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(items));
}

export const useBasketStore = create<BasketState>((set, get) => ({
  items: loadBasket(),
  addItem: (item) => {
    const exists = get().items.some((x) => x.id === item.id);
    if (exists) return;
    const next = [...get().items, item];
    persist(next);
    set({ items: next });
  },
  addMany: (incoming) => {
    const existingIds = new Set(get().items.map((x) => x.id));
    const additions = incoming.filter((item) => !existingIds.has(item.id));
    if (additions.length === 0) return;
    const next = [...get().items, ...additions];
    persist(next);
    set({ items: next });
  },
  removeItem: (id) => {
    const next = get().items.filter((x) => x.id !== id);
    persist(next);
    set({ items: next });
  },
  moveItem: (index, direction) => {
    const list = [...get().items];
    const target = direction === "up" ? index - 1 : index + 1;
    if (target < 0 || target >= list.length) return;
    [list[index], list[target]] = [list[target], list[index]];
    persist(list);
    set({ items: list });
  },
  hasItem: (id) => get().items.some((x) => x.id === id),
  clear: () => {
    persist([]);
    set({ items: [] });
  },
}));
