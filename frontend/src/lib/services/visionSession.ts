import { drafts, type DraftJob } from '$lib/api/drafts';
import { getAiRequestTimeoutMs } from '$lib/api/aiTimeout';
import { createUuidV4 } from '$lib/utils/uuid';
import { ApiError, request } from '$lib/api/client';
import { llmProfiles, type VisionReadiness } from '$lib/api/settings';
import { authStore } from '$lib/stores/auth.svelte';
import { collectionStore } from '$lib/stores/collection.svelte';
import { abortSignalAny } from '$lib/utils/abortSignal';

export interface VisionOperation {
	jobs?: DraftJob[];
	draftId: string;
	revision: number;
	generation: number;
	contextId: string | null;
	collectionId: string | null;
	readiness: VisionReadiness;
}

class VisionSession {
	private id: string | null = null;
	private jobs: DraftJob[] = [];
	revision = 0;
	serverRevision: number | null = null;
	private generation = 0;
	private active = new Map<string, { controller: AbortController; operation: VisionOperation }>();

	get draftId(): string {
		return (this.id ??= createUuidV4());
	}

	restore(id: string, revision = 0, jobs: DraftJob[] = []): void {
		this.jobs = jobs;
		this.invalidate();
		this.id = id;
		this.serverRevision = null;
		this.revision =
			Number.isSafeInteger(revision) && revision >= 0 && revision < 2147483647 ? revision : 0;
	}

	reset(): void {
		this.invalidate();
		this.id = null;
		this.jobs = [];
		this.serverRevision = null;
		this.revision = 0;
	}

	invalidate(): void {
		this.generation++;
		for (const active of this.active.values()) {
			active.controller.abort();
		}
	}

	get nextRevision(): number {
		return this.jobs[0]?.analysis_revision ?? this.revision + 1;
	}

	discardJobs(): void {
		this.jobs = [];
	}

	async waitForJobs(): Promise<void> {
		// The running CLI holds the only worker slot. Check the queue before readiness.
		const generation = this.generation;
		const id = this.draftId;
		const deadline = Date.now() + 300000;
		for (const job of this.jobs) {
			while (generation === this.generation) {
				const value = await drafts.job(id, job.job_id, 'status');
				if (generation !== this.generation) return;
				if (value.job_id !== job.job_id) throw new Error('Reopen the draft to check the analysis.');
				if (value.status === 'succeeded' || value.status === 'awaiting_submission') break;
				if (value.status === 'failed' || value.status === 'cancelled') {
					this.discardJobs();
					throw new Error(
						'The previous analysis stopped. Review the photos before a new analysis.'
					);
				}
				if (Date.now() >= deadline)
					throw new Error('The analysis is still active. Resume it later.');
				await new Promise((resolve) => setTimeout(resolve, 1000));
			}
		}
	}

	get hasJobs(): boolean {
		return this.jobs.length > 0;
	}

	cancelWaiting(): void {
		for (const job of this.jobs) {
			void drafts.job(this.draftId, job.job_id, 'cancel').catch(() => {});
		}
		this.discardJobs();
	}

	async begin(resume = false): Promise<VisionOperation> {
		this.invalidate();
		const generation = this.generation;
		const draftId = this.draftId;
		if (this.revision >= 2147483647) throw new Error('Start a new scan before another analysis.');
		const jobs = resume ? this.jobs : [];
		this.jobs = [];
		const revision = jobs.length ? jobs[0].analysis_revision : ++this.revision;
		this.revision = revision;
		const contextId = authStore.contextId;
		const collectionId = collectionStore.selectedId;
		const readiness = await llmProfiles.readiness();
		const operation = { draftId, revision, generation, contextId, collectionId, readiness, jobs };
		if (
			jobs.some(
				(job) => job.analysis_revision !== revision || job.profile !== readiness.profile_revision
			) ||
			(jobs.length && readiness.backend !== 'codex_cli')
		)
			throw new Error('The analysis profile changed. Review the photos before a new analysis.');
		this.check(operation);
		if (!readiness.ready) {
			throw new Error(
				readiness.message ||
					`The selected AI connection is not ready (${readiness.reason || 'not_ready'}).`
			);
		}
		return operation;
	}

	check(operation: VisionOperation): void {
		if (
			operation.generation !== this.generation ||
			operation.draftId !== this.id ||
			operation.contextId !== authStore.contextId ||
			operation.collectionId !== collectionStore.selectedId
		)
			throw new DOMException('The analysis context changed.', 'AbortError');
	}

	private cancelRequest(id: string, operation: VisionOperation): void {
		if (operation.readiness.backend !== 'codex_cli') return;
		void request('/tools/vision/cancel', {
			method: 'POST',
			timeout: 5000,
			skipAuthRetry: true,
			body: JSON.stringify({
				request_id: id,
				draft_id: operation.draftId,
				analysis_revision: operation.revision,
			}),
		}).catch(() => {});
	}

	async run<T>(
		operation: VisionOperation | undefined,
		signal: AbortSignal | undefined,
		send: (
			headers: Record<string, string>,
			signal: AbortSignal,
			timeout: number | undefined
		) => Promise<T>,
		photoId?: string
	): Promise<T> {
		const selected = operation ?? (await this.begin());
		this.check(selected);
		const queued = selected.readiness.backend === 'codex_cli' && photoId;
		const id = selected.jobs?.find((job) => job.photo_id === photoId)?.job_id ?? createUuidV4();
		const controller = new AbortController();
		const combined = signal ? abortSignalAny([signal, controller.signal]) : controller.signal;
		const cancel = () => this.cancelRequest(id, selected);
		combined.addEventListener('abort', cancel, { once: true });
		this.active.set(id, { controller, operation: selected });
		try {
			const headers: Record<string, string> = {
				'X-Request-ID': id,
				...(queued ? { 'X-Companion-Photo-ID': queued } : {}),
				'X-Companion-Draft-ID': selected.draftId,
				'X-Companion-Analysis-Revision': String(selected.revision),
				'X-Companion-Vision-Profile': selected.readiness.profile_revision,
			};
			if (selected.readiness.backend === 'litellm' && this.serverRevision !== null)
				headers['X-Companion-Draft-Revision'] = String(this.serverRevision);
			const timeout =
				selected.readiness.backend === 'codex_cli'
					? (selected.readiness.timeout_seconds + 15) * 1000
					: getAiRequestTimeoutMs();
			let result: T;
			try {
				result = await send(headers, combined, timeout);
			} catch (error) {
				this.check(selected);
				if (
					combined.aborted ||
					selected.readiness.backend !== 'litellm' ||
					!(error instanceof ApiError) ||
					error.status !== 409
				)
					throw error;
				const data = error.data as { code?: unknown; retry_id?: unknown } | null;
				if (
					data?.code !== 'VISION_API_UNKNOWN' ||
					typeof data.retry_id !== 'string' ||
					!window.confirm(
						'The previous API request may have incurred a charge. Send another paid request for these photos?'
					)
				)
					throw error;
				this.check(selected);
				if (combined.aborted) throw error;
				result = await send(
					{ ...headers, 'X-Request-ID': createUuidV4(), 'X-Companion-Retry-ID': data.retry_id },
					combined,
					timeout
				);
			}
			this.check(selected);
			if (combined.aborted) throw new DOMException('Analysis cancelled.', 'AbortError');
			return result;
		} finally {
			combined.removeEventListener('abort', cancel);
			this.active.delete(id);
		}
	}
}

export const visionSession = new VisionSession();
