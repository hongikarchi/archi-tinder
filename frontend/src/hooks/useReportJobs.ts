import { useSyncExternalStore } from 'react'
import { generateReport } from '../api/projects.ts'
import { createReportJobs } from '../utils/reportJobs.ts'

// App-wide in-flight store for report generation + regeneration (see utils/reportJobs.ts).
export const reportJobs = createReportJobs(generateReport)

/** Subscribe to one board's regeneration outcome: { failed }. */
export function useReportRegenState(projectId: string | undefined) {
  const failed = useSyncExternalStore(reportJobs.subscribe, () => reportJobs.regenFailed(projectId))
  return { failed }
}
