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

export type PreviewProgress = {
  done?: number;
  total?: number;
  phase?: string | null;
};

export type PreviewPlan = {
  status?: string | null;
  error?: string | null;
  started_at?: string | null;
  progress?: PreviewProgress | null;
};

export type PreviewProgressUpdate = {
  status: string;
  phase: string;
  done: number;
  total: number;
  elapsedMs: number;
};

type PreviewClient = {
  post: <T>(path: string, body?: unknown) => Promise<T>;
  get: <T>(path: string) => Promise<T>;
  wait: (ms: number) => Promise<void>;
  now?: () => number;
};

const WAITING = new Set(['queued', 'running']);

const PHASE_LABEL: Record<string, string> = {
  queued: 'Waiting to start',
  starting: 'Starting the competitor search',
  searching: 'Searching competitor sites',
  reading: 'Reading competitor pages',
  done: 'Scoring finished',
};

export function previewPhaseLabel(phase: string | null | undefined): string {
  if (!phase) return 'Competitor preview';
  return PHASE_LABEL[phase] ?? phase.replaceAll('_', ' ');
}

export function formatElapsed(elapsedMs: number): string {
  const totalSeconds = Math.max(0, Math.floor(elapsedMs / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  if (minutes <= 0) return `${seconds}s`;
  return `${minutes}m ${seconds.toString().padStart(2, '0')}s`;
}

export async function proposeFromPreview(
  client: PreviewClient,
  options?: {
    attempts?: number;
    waitMs?: number;
    stallMs?: number;
    onProgress?: (update: PreviewProgressUpdate) => void;
  },
): Promise<CompetitionApplyResult> {
  const started = await client.post<{ preview_id: string }>(
    '/api/v1/listing-capture/competition/previews',
    {},
  );
  const waitMs = options?.waitMs ?? 1000;
  const path = `/api/v1/listing-capture/competition/previews/${started.preview_id}`;
  const clock = client.now ?? (() => Date.now());
  const startedAt = clock();
  const limit = options?.attempts;
  const stallMs = options?.stallMs ?? 10 * 60 * 1000;
  let polls = 0;
  let lastKey = '';
  let lastChange = startedAt;
  while (limit == null || polls < limit) {
    polls += 1;
    const plan = await client.get<PreviewPlan>(path);
    const status = plan.status ?? '';
    const progress = plan.progress ?? {};
    const startedMs = plan.started_at ? Date.parse(plan.started_at) : Number.NaN;
    const elapsedMs = Number.isFinite(startedMs) ? Math.max(0, clock() - startedMs) : clock() - startedAt;
    const done = Number(progress.done || 0);
    const total = Number(progress.total || 0);
    const phase = String(progress.phase || status || 'queued');
    options?.onProgress?.({
      status: status || 'queued',
      phase,
      done,
      total,
      elapsedMs,
    });
    const key = `${status}:${phase}:${done}:${total}`;
    if (key !== lastKey) {
      lastKey = key;
      lastChange = clock();
    } else if (WAITING.has(status || 'queued') && clock() - lastChange >= stallMs) {
      throw new Error('The preview stopped reporting progress. It may still finish in the background.');
    }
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
