/** How long a merge dialog waits for the worker. Tests shorten these. */
export const mergeTaskPoll = { attempts: 120, intervalMs: 1500 };

export const MERGE_RESULT_UNKNOWN =
  'The merge result is unknown. It may still finish. Check the customers before trying again.';
