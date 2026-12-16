<script lang="ts">
	import { onMount } from 'svelte';
	import { drafts, type DraftJob, type JobStatus } from '$lib/api/drafts';
	import Button from './Button.svelte';

	let {
		id,
		jobs,
		confirmed,
		remove,
	}: { id: string; jobs: DraftJob[]; confirmed?: boolean; remove: () => Promise<void> } = $props();
	let states = $state<Record<string, JobStatus>>({});
	let error = $state('');
	let busy = $state(false);
	let active = false;
	let waiting = $derived(
		jobs.some(
			(job) => !states[job.job_id] || ['running', 'queued'].includes(states[job.job_id].status)
		)
	);

	async function run(action: 'status' | 'cancel' | 'retry' | 'delete', job?: DraftJob) {
		if (busy) return;
		busy = true;
		error = '';
		try {
			if (action === 'delete') {
				if (!confirmed && !waiting && window.confirm('Delete this draft and its photos?'))
					await remove();
			} else {
				for (const entry of job ? [job] : jobs) {
					if (!active) return;
					const status = await drafts.job(id, entry.job_id, action);
					if (active && status.job_id === entry.job_id) states[entry.job_id] = status;
				}
			}
		} catch {
			if (active) error = 'Could not update the draft. Check your connection and try again.';
		} finally {
			busy = false;
		}
	}
	onMount(() => {
		active = true;
		if (jobs.length) void run('status');
		return () => {
			active = false;
		};
	});
</script>

<div
	class="mb-5 space-y-2 rounded-xl border border-neutral-700 bg-neutral-900 p-3 text-body-sm text-neutral-200"
>
	{#if confirmed}<p>Resume this session to check the save in Homebox.</p>{/if}
	{#each jobs as job, i (job.job_id)}
		{@const state = states[job.job_id]}
		<div class="flex flex-wrap items-center justify-between gap-2">
			<span
				>Photo {i + 1} · {state?.status === 'awaiting_submission'
					? 'Resume analysis to submit this photo'
					: (state?.status ?? 'Checking…')}{state?.interrupted ? ' (interrupted)' : ''}</span
			>
			{#if state?.status === 'running' || state?.status === 'queued'}
				<Button size="sm" variant="secondary" disabled={busy} onclick={() => run('cancel', job)}
					>Cancel analysis</Button
				>
			{:else if state?.status === 'failed' && state.interrupted}
				<Button size="sm" variant="secondary" disabled={busy} onclick={() => run('retry', job)}
					>Retry interrupted analysis</Button
				>
			{/if}
		</div>
	{/each}
	<div class="flex flex-wrap gap-2">
		{#if jobs.length}
			<Button size="sm" variant="secondary" disabled={busy} onclick={() => run('status')}
				>Refresh status</Button
			>
		{/if}
		{#if !confirmed}
			<Button size="sm" variant="secondary" disabled={busy || waiting} onclick={() => run('delete')}
				>Delete draft</Button
			>
		{/if}
	</div>
	{#if error}<p role="alert">{error}</p>{/if}
</div>
