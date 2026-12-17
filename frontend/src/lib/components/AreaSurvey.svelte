<script lang="ts">
	import { onDestroy } from 'svelte';
	import { ApiError, request } from '$lib/api/client';
	import Button from './Button.svelte';

	type Survey = {
		boxes: { id: string; name: string; closed: boolean }[];
		blockers: { name: string; status: string; draft_id?: string; index?: number }[];
		history: {
			session_id: string;
			finished_at: string | null;
			has_photo: boolean;
			attachment_id: string | null;
		}[];
	};
	const { id, name }: { id: string; name: string } = $props();
	const base = $derived('/packing/areas/' + encodeURIComponent(id));
	let survey = $state<Survey | null>(null);
	let latest = $derived(survey?.history[0]);
	let selected = $state<FileList>();
	let busy = $state(false);
	let message = $state('');
	let active = true;
	onDestroy(() => {
		active = false;
	});

	async function check(action: 'refresh' | 'start' | 'finish') {
		if (busy) return;
		busy = true;
		message = '';
		try {
			if (action === 'start') {
				survey = await request<Survey>(base + '/start', {
					method: 'POST',
					body: JSON.stringify({ previous: latest?.session_id ?? null }),
				});
				return;
			}
			if (action === 'finish' && latest && !latest.finished_at) {
				const data = new FormData();
				if (!latest.has_photo) {
					const file = selected?.[0];
					if (!file) return;
					data.append('file', file);
				}
				await request(base + '/' + latest.session_id + '/finish', {
					method: 'POST',
					body: data,
					timeout: 120_000,
				});
				if (!active) return;
				selected = undefined;
			}
			survey = await request<Survey>(base);
		} catch (error) {
			const detail =
				error instanceof ApiError
					? (error.data as { detail?: string | { reason?: string } })?.detail
					: undefined;
			message =
				(typeof detail === 'string' ? detail : detail?.reason) ??
				'Check the area again before repeating the action.';
			if (active && action !== 'refresh') {
				try {
					survey = await request<Survey>(base);
				} catch {
					survey = null;
				}
			}
		} finally {
			busy = false;
		}
	}
</script>

<details
	class="rounded-xl border border-neutral-700 bg-neutral-900/50 p-4 text-body-sm"
	ontoggle={(event) => {
		if (event.currentTarget.open) void check('refresh');
	}}
>
	<summary class="cursor-pointer font-medium wrap-break-word text-neutral-100"
		>Area overview · {name}</summary
	>
	<div class="mt-3 space-y-3">
		<p class="text-neutral-400">
			This manual check records your progress. It does not verify every item in the area.
		</p>
		{#if busy}<p role="status">Checking {name}…</p>{/if}
		{#if message}<p role="alert" class="wrap-break-word text-neutral-100">{message}</p>{/if}
		{#if survey}
			<ul class="space-y-1">
				{#each survey.boxes as box (box.id)}
					<li class="wrap-break-word">{box.name} · {box.closed ? 'Closed' : 'In progress'}</li>
				{:else}
					<li>No recorded boxes here.</li>
				{/each}
			</ul>
			{#if survey.blockers.length}
				<div role="alert" class="space-y-1 text-warning-400">
					<p>Finish these operations first</p>
					{#each survey.blockers as blocker, i (i)}
						<p class="wrap-break-word">
							{blocker.name} · {blocker.status}
							{blocker.draft_id ?? ''}
							{blocker.index !== undefined ? ' · Item ' + (blocker.index + 1) : ''}
						</p>
					{/each}
				</div>
			{/if}
			{#if !latest || latest.finished_at}
				<Button full variant="secondary" disabled={busy} onclick={() => check('start')}
					>{latest ? 'Continue inventory' : 'Start area check'}</Button
				>
			{:else}
				{#if !latest.has_photo}
					<label class="block"
						>Overview photo
						<input
							type="file"
							disabled={busy}
							accept="image/jpeg,image/heic,image/heif,image/png,image/webp"
							class="mt-2 block w-full min-w-0"
							bind:files={selected}
						/>
					</label>
				{:else}
					<p>Check the existing upload before continuing.</p>
				{/if}
				<Button
					full
					variant="primary"
					disabled={busy || survey.blockers.length > 0 || (!selected?.length && !latest.has_photo)}
					onclick={() => check('finish')}
					>{latest.has_photo ? 'Verify and finish area' : 'Confirm photo and finish area'}</Button
				>
			{/if}
			{#each survey.history.filter((event) => event.finished_at) as event (event.session_id)}
				<p class="wrap-break-word text-neutral-300">
					Manual check completed · {new Date(event.finished_at!).toLocaleString()}<br />Photo · {event.attachment_id}
				</p>
			{/each}
		{/if}
		<Button full variant="ghost" disabled={busy} onclick={() => check('refresh')}
			>Check area again</Button
		>
	</div>
</details>
