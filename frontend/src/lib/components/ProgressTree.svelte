<script lang="ts">
	import { request } from '$lib/api/client';
	import { locationStore } from '$lib/stores/locations.svelte';
	import { locationNavigator } from '$lib/services/locationNavigator.svelte';
	import Button from './Button.svelte';

	const states = {
		not_started: 'Not started',
		in_progress: 'In progress',
		needs_review: 'Needs review',
		complete: 'Complete',
		recount_required: 'Recount required',
	};
	type Row = {
		id: string;
		name: string;
		state: keyof typeof states;
		depth: number;
		location_id: string | null;
		records: number | null;
		by_unit: Record<string, number> | null;
		unreviewed: number | null;
		blockers: { status: string; draft_id?: string }[];
	};
	type Progress = { complete: boolean; rows: Row[]; last_id: string | null };
	let result = $state<Progress | null>(null);
	let busy = $state(false);
	let failed = $state(false);
	const last = $derived(result?.rows.find((row) => row.id === result?.last_id));
	const location = $derived(
		last && locationStore.flatList.find((item) => item.location.id === last.location_id)
	);
	async function refresh() {
		if (busy) return;
		busy = true;
		failed = false;
		result = null;
		try {
			result = await request<Progress>('/inventory/progress', { timeout: 65_000 });
		} catch {
			failed = true;
		} finally {
			busy = false;
		}
	}
</script>

<details
	class="mb-4 rounded-xl border border-neutral-700 bg-neutral-900/50 px-4 py-3 text-body-sm"
	ontoggle={(e) => {
		if (e.currentTarget.open) void refresh();
	}}
>
	<summary class="cursor-pointer font-medium text-neutral-100">Inventory progress</summary>
	<div class="mt-3 space-y-3">
		<p class="text-neutral-400">
			Counts include nested records. Quantities include only reviewed items with a known unit.
			Completion is a manual check.
		</p>
		{#if busy}<p role="status">Reading inventory…</p>{/if}
		{#if failed || result?.complete === false}<p role="alert">
				Some records are unavailable. Check again before using the counts.
			</p>{/if}
		{#if result?.complete && last && location}
			<Button
				full
				variant="secondary"
				onclick={() => {
					if (location) locationNavigator.selectLocation(location.location, location.path);
				}}>Return to {location.location.name}</Button
			>
			<p class="text-neutral-400 wrap-break-word">Last activity · {last.name}</p>
		{/if}
		{#if result}
			<ul class="max-h-96 space-y-2 overflow-auto">
				{#each result.rows as row (row.id)}
					<li
						class="rounded-lg border border-neutral-800 p-3 wrap-break-word"
						style:margin-left={Math.min(row.depth, 4) * 10 + 'px'}
					>
						<p class="font-medium text-neutral-100">{row.name} · {states[row.state]}</p>
						{#if row.records !== null && row.by_unit}
							<p class="text-neutral-300">
								{row.records}
								{row.records === 1
									? 'record'
									: 'records'}{#each Object.entries(row.by_unit) as [unit, n] (unit)}
									· {n} {unit}{/each}
							</p>
							{#if row.unreviewed}<p class="text-neutral-400">
									{row.unreviewed} without a verified count
								</p>{/if}
						{/if}
						{#each row.blockers as b, i (i)}<p class="text-warning-400">
								{b.status}
								{b.draft_id ?? ''}
							</p>{/each}
					</li>
				{/each}
			</ul>
		{/if}
		<Button full variant="ghost" disabled={busy} onclick={refresh}>Refresh progress</Button>
	</div>
</details>
