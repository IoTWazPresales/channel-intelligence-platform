'use client';

import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useRef, useState } from 'react';

import { safeDisplayError } from '@/lib/api';

import type { CporEntityTabId } from './cporHistoricalSteward.config';
import { useCporImporter } from './cporImporter';

/** Quick actions one after another lead to one refresh, this long after the last. */
export const CPOR_REFRESH_DELAY_MS = 600;

/** One name of the list while its save runs, and after it until the list is read again. */
export type CporSaveTarget = {
  key: string;
  label: string;
  /** Some of its rows stay open, so it stays in the list, locked until its new state is known. */
  partial?: boolean;
};

type RowState = { state: 'saving' | 'saved' | 'partial'; at: number };

export const cporRowKey = (entity: CporEntityTabId | string, token: string) => `${entity}:${token.trim()}`;

function without<T>(from: ReadonlyMap<string, T>, keys: string[]): ReadonlyMap<string, T> {
  const next = new Map(from);
  keys.forEach((k) => next.delete(k));
  return next;
}

/**
 * Saves on the CPOR matching list. A save locks only its own names; they leave the list when it
 * returns, and come back with a message when it fails. Suggestions and totals follow in one
 * background refresh after the last save.
 *
 * ``listReadAt``: when the shown list was read. Any read that was running when a save started or
 * returned is stopped, so a list read later than a save always knows about it.
 */
export function useCporSaves(importJobId: number | null, listReadAt: number) {
  const qc = useQueryClient();
  const { steward } = useCporImporter();
  const [rows, setRows] = useState<ReadonlyMap<string, RowState>>(() => new Map());
  const [failures, setFailures] = useState<ReadonlyMap<string, string>>(() => new Map());
  const [refreshDue, setRefreshDue] = useState(false);
  const running = useRef(new Map<string, true>());
  const open = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mounted = useRef(true);

  const summaryKey = steward.summaryQueryKey(importJobId ?? 0);
  const keyRef = useRef(summaryKey);
  keyRef.current = summaryKey;

  const refreshNow = useCallback(() => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    if (mounted.current) setRefreshDue(false);
    void qc.invalidateQueries({ queryKey: keyRef.current });
  }, [qc]);

  /** Read the list again once no save is running and none follows shortly. */
  const refreshSoon = useCallback(() => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    if (open.current > 0) return;
    if (!mounted.current) {
      refreshNow();
      return;
    }
    setRefreshDue(true);
    timer.current = setTimeout(refreshNow, CPOR_REFRESH_DELAY_MS);
  }, [refreshNow]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      if (timer.current) refreshNow();
    };
  }, [refreshNow]);

  // A list read after the save shows it, so there is nothing left to hide or lock.
  useEffect(() => {
    setRows((prev) => {
      const done = [...prev].filter(([, r]) => r.state !== 'saving' && r.at < listReadAt).map(([k]) => k);
      return done.length ? without(prev, done) : prev;
    });
  }, [listReadAt]);

  /** Runs one save. False when it failed (the message is in ``failures``) or a name is already saving. */
  const save = useCallback(
    async (
      targets: CporSaveTarget[],
      /** Can answer with the names that were not done (``stillOpen``): those come back at once. */
      send: () => Promise<unknown>
    ): Promise<boolean> => {
      const keys = targets.map((t) => t.key);
      if (keys.some((k) => running.current.has(k))) return false;
      keys.forEach((k) => running.current.set(k, true));
      open.current += 1;
      if (timer.current) clearTimeout(timer.current);
      timer.current = null;
      setFailures((prev) => without(prev, keys));
      setRows((prev) => new Map([...prev, ...keys.map((k) => [k, { state: 'saving', at: 0 }] as const)]));
      void qc.cancelQueries({ queryKey: keyRef.current });
      let failure: string | null = null;
      let stillOpen: string[] = [];
      try {
        const answer = await send();
        stillOpen = (answer as { stillOpen?: string[] } | undefined)?.stillOpen ?? [];
      } catch (e) {
        failure = safeDisplayError(e);
      }
      // A read that started while this save ran may not know about it.
      void qc.cancelQueries({ queryKey: keyRef.current });
      keys.forEach((k) => running.current.delete(k));
      open.current -= 1;
      if (mounted.current) {
        const at = Date.now();
        if (failure == null) {
          setRows((prev) => new Map([
            ...without(prev, stillOpen),
            ...targets.filter((t) => !stillOpen.includes(t.key)).map((t) => [t.key, { state: t.partial ? 'partial' : 'saved', at }] as const),
          ]));
        } else {
          setRows((prev) => without(prev, keys));
          const names = targets.length > 3 ? `${targets.length} names` : targets.map((t) => t.label).join(', ');
          setFailures((prev) => new Map([...prev, [keys.join('|'), `Not saved: ${names}. ${failure}`]]));
        }
      }
      refreshSoon();
      return failure == null;
    },
    [qc, refreshSoon]
  );

  return {
    save,
    refreshSoon,
    refreshDue,
    /** A save is running somewhere on this list. */
    saving: [...rows.values()].some((r) => r.state === 'saving'),
    isHidden: (key: string) => rows.get(key)?.state === 'saved',
    isSaving: (key: string) => rows.get(key)?.state === 'saving',
    /** What the row says while it is locked, or null. */
    lockLabel: (key: string) => {
      const state = rows.get(key)?.state;
      return state === 'saving' ? 'Saving…' : state === 'partial' ? 'Updating…' : null;
    },
    failures: [...failures.values()],
    clearFailures: () => setFailures(new Map()),
  };
}
