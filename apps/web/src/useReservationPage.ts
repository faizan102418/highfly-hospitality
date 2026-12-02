import { useEffect, useState } from 'react';

export type ReservationRecord = {
  id: number; guest_id: number; guest_name: string; check_in: string; check_out: string;
  status: string; room_ids: number[]; folio_id: number;
};

type ReservationPage = { items: ReservationRecord[]; total: number };
type Api = <T>(path: string, options?: RequestInit) => Promise<T>;

export function useReservationPage(api: Api, params: string, page: number, size: number) {
  const [result, setResult] = useState<ReservationPage>({ items: [], total: 0 });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError('');
    const query = new URLSearchParams(params);
    query.set('limit', String(size));
    query.set('offset', String((page - 1) * size));
    const timer = window.setTimeout(async () => {
      try {
        const data = await api<ReservationPage>(`/api/reservations/register?${query}`, { signal: controller.signal });
        if (!controller.signal.aborted) setResult(data);
      } catch (err) {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : 'Unable to load reservations.');
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }, 180);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [api, params, page, size, revision]);
  return { ...result, loading, error, reload: () => setRevision(value => value + 1) };
}
