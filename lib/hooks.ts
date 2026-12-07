"use client";

import { useCallback, useEffect, useEffectEvent, useState } from "react";

export interface AsyncState<T> {
  data: T | undefined;
  error: Error | undefined;
  loading: boolean;
  reload: () => void;
}

interface Result<T> {
  key: string;
  data?: T;
  error?: Error;
}

/** Minimal data hook: runs `fn` when deps change, with optional polling. Keeps the last data while refetching. */
export function useAsync<T>(fn: () => Promise<T>, deps: unknown[], pollMs?: number | false): AsyncState<T> {
  const [tick, setTick] = useState(0);
  const [result, setResult] = useState<Result<T>>({ key: "" });
  const key = JSON.stringify(deps);
  const run = useEffectEvent(() => fn());

  useEffect(() => {
    let cancelled = false;
    run().then(
      (data) => !cancelled && setResult({ key, data }),
      (error: Error) => !cancelled && setResult((r) => ({ key, data: r.key === key ? r.data : undefined, error })),
    );
    return () => {
      cancelled = true;
    };
  }, [key, tick]);

  useEffect(() => {
    if (!pollMs) return;
    const t = setInterval(() => setTick((n) => n + 1), pollMs);
    return () => clearInterval(t);
  }, [pollMs]);

  const reload = useCallback(() => setTick((n) => n + 1), []);
  const fresh = result.key === key;
  return {
    data: fresh ? result.data : undefined,
    error: fresh ? result.error : undefined,
    loading: !fresh,
    reload,
  };
}
