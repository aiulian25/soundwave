/** Sort subscriptions using this account's settings and a read-only offline fallback. */
import { useEffect, useMemo } from 'react';
import { arrayMove } from '@dnd-kit/sortable';
import type { DragEndEvent } from '@dnd-kit/core';
import { useSettings } from '../context/SettingsContext';
import { dataOwner, orderCacheKey, pendingLogout, type SubscriptionOrderKey } from '../utils/accountData';

type ItemId = string | number;

interface UseSortableItemsOptions<T> {
  items: T[];
  storageKey: SubscriptionOrderKey;
  getItemId: (item: T) => ItemId;
}

function cachedOrder(key: string) {
  try {
    return JSON.parse(localStorage.getItem(key) ?? 'null');
  } catch (error) {
    if (error instanceof SyntaxError) return null;
    throw error;
  }
}

export function useSortableItems<T>({ items, storageKey, getItemId }: UseSortableItemsOptions<T>) {
  const { confirmedSettings, loading, error, getExtraSetting, updateExtraSetting } = useSettings();
  const owner = pendingLogout() ? null : dataOwner();
  const canSort = owner !== null && confirmedSettings?.owner === owner;

  // Mirror only acknowledged settings. A failed drag or reset can be followed
  // by a failed reload, in which case the last confirmed order is still usable.
  useEffect(() => {
    if (!canSort || dataOwner() !== owner || pendingLogout()) return;
    const key = orderCacheKey(storageKey, owner);
    const confirmed = confirmedSettings.extras[storageKey];
    if (!Array.isArray(confirmed)) {
      localStorage.removeItem(key);
      return;
    }
    try {
      localStorage.setItem(key, JSON.stringify(confirmed));
    } catch (error) {
      if (!(error instanceof DOMException && error.name === 'QuotaExceededError')) throw error;
      localStorage.removeItem(key);
    }
  }, [canSort, confirmedSettings, owner, storageKey]);

  // Missing and explicitly reset server orders both mean default order. Never
  // promote a browser cache into extra_settings, even on the first visit.
  const order = useMemo(() => {
    const value = canSort ? getExtraSetting(storageKey)
      : owner && !loading && error ? cachedOrder(orderCacheKey(storageKey, owner)) : null;
    return Array.isArray(value) ? value : null;
  }, [canSort, getExtraSetting, storageKey, owner, loading, error]);

  const sortedItems = useMemo(() => {
    if (!order) return items;
    const rank = new Map(order.map((id, index) => [id, index]));
    const position = (item: T) => rank.get(getItemId(item)) ?? order.length;
    return [...items].sort((a, b) => position(a) - position(b));
  }, [items, order, getItemId]);

  const saveOrder = (next: ItemId[] | null) => {
    if (!canSort || dataOwner() !== owner || pendingLogout()) return;
    void updateExtraSetting(storageKey, next);
  };

  const handleDragEnd = ({ active, over }: DragEndEvent) => {
    if (!over || active.id === over.id || !canSort) return;
    const ids = sortedItems.map(getItemId);
    const from = ids.indexOf(active.id);
    const to = ids.indexOf(over.id);
    if (from < 0 || to < 0) return;
    saveOrder(arrayMove(ids, from, to));
  };

  return {
    sortedItems,
    handleDragEnd,
    resetOrder: () => saveOrder(null),
    hasCustomOrder: order !== null,
    canSort,
  };
}
