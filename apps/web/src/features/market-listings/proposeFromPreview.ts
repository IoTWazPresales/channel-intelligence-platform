/** Propose candidates: start the scored preview, then apply that plan.

The apply route is the only mapping writer. This does not post
`/competition/mappings/propose`.
*/

export type CompetitionApplyResult = {
  auto: number;
  queued: { id?: string | null }[];
  prices: number;
  dropped: number;
};

type PreviewPlan = {
  status?: string | null;
  error?: string | null;
};

type PreviewClient = {
  post: <T>(path: string, body?: unknown) => Promise<T>;
  get: <T>(path: string) => Promise<T>;
  wait: (ms: number) => Promise<void>;
};

const WAITING = new Set(['queued', 'running']);

export async function proposeFromPreview(
  client: PreviewClient,
  options?: { attempts?: number; waitMs?: number },
): Promise<CompetitionApplyResult> {
  const started = await client.post<{ preview_id: string }>(
    '/api/v1/listing-capture/competition/previews',
    {},
  );
  const attempts = options?.attempts ?? 120;
  const waitMs = options?.waitMs ?? 1000;
  const path = `/api/v1/listing-capture/competition/previews/${started.preview_id}`;
  for (let i = 0; i < attempts; i += 1) {
    const plan = await client.get<PreviewPlan>(path);
    const status = plan.status ?? '';
    if (status === 'done') {
      return client.post<CompetitionApplyResult>(`${path}/apply`, {});
    }
    if (status && !WAITING.has(status)) {
      throw new Error(plan.error || status);
    }
    await client.wait(waitMs);
  }
  throw new Error('Preview is still running');
}
