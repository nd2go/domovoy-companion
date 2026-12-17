<script lang="ts">
	import { request } from '$lib/api/client';
	import Button from '$lib/components/Button.svelte';

	type Totals = {
		scans: number;
		calls: number;
		failures: number;
		cost_nano: number;
		average_nano: number | null;
		held_nano: number;
		unknown: number;
	};
	type Usage = {
		model: string | null;
		reservation_nano: number | null;
		limits: Record<string, number | null>;
		warnings: string[];
		blocked: string[];
		day: Totals;
		month: Totals;
		card?: Totals;
		recent: {
			id: number;
			draft: string | null;
			model: string;
			action: string;
			photos: number;
			attempt: number;
			elapsed_ms: number | null;
			cost: number | null;
			reserved: number | null;
			result: string;
			input_tokens: number | null;
			output_tokens: number | null;
		}[];
	};

	let usage = $state<Usage>();
	let loading = $state(false);
	let failed = $state(false);
	let draft = $state<string | null>(null);
	const usd = new Intl.NumberFormat('en-US', {
		style: 'currency',
		currency: 'USD',
		maximumFractionDigits: 9,
	});
	const money = (value: number | null) => (value === null ? 'Unknown' : usd.format(value / 1e9));

	async function load(id: string | null = null) {
		if (loading) return;
		loading = true;
		failed = false;
		try {
			const query = id ? '?draft_id=' + encodeURIComponent(id) : '';
			usage = await request<Usage>('/tools/vision/usage' + query);
			draft = id;
		} catch {
			usage = undefined;
			failed = true;
		} finally {
			loading = false;
		}
	}
</script>

<section class="card space-y-3 text-body-sm text-neutral-300">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<h2 class="text-h3 font-semibold text-neutral-100">Vision API usage</h2>
		<Button variant="secondary" disabled={loading} onclick={() => load()}>
			{loading ? 'Loading…' : draft && usage ? 'All scans' : usage ? 'Refresh usage' : 'Show usage'}
		</Button>
	</div>
	{#if failed}
		<p role="alert">Could not load API usage. Please try again.</p>
	{:else if usage}
		{#if usage.model}
			<p class="wrap-break-word">
				{usage.model} · Reservation per call {money(usage.reservation_nano)}
			</p>
			<p>
				Server limits {Object.entries(usage.limits)
					.map(([name, value]) => name + ' ' + (value === null ? 'off' : money(value)))
					.join(' · ')}
			</p>
			{#if usage.blocked.length}
				<p role="alert" class="text-error-400">
					API scan blocked. Check the price and the {usage.blocked.join(' and ')} limit.
				</p>
			{:else if usage.warnings.length}
				<p role="status">Near the {usage.warnings.join(' and ')} limit.</p>
			{/if}
		{/if}
		<p class="text-neutral-400">
			Your scans in UTC. Amounts use the configured prices. Held amounts await confirmation.
		</p>
		<div class="grid gap-3 sm:grid-cols-2">
			{#each [['Today', usage.day], ['This month', usage.month], ['Selected card', usage.card]] as [label, totals] (String(label))}
				{#if totals && typeof totals !== 'string'}
					<div class="space-y-1 rounded-lg bg-neutral-800 p-3">
						<p class="font-medium text-neutral-100">{label} · {money(totals.cost_nano)} recorded</p>
						<p>{totals.scans} scans · {totals.calls} calls · {totals.failures} failed</p>
						<p>Held {money(totals.held_nano)} · Unpriced {totals.unknown}</p>
						{#if totals.average_nano != null}<p>
								Average per scan {money(totals.average_nano)}
							</p>{/if}
					</div>
				{/if}
			{/each}
		</div>
		{#if draft}<p class="break-all">Card {draft}</p>{/if}
		<details>
			<summary class="cursor-pointer">Recent calls ({usage.recent.length})</summary>
			{#each usage.recent as row (row.id)}
				<div class="space-y-1 border-b border-neutral-700 py-3 wrap-break-word">
					<p>#{row.id} · {row.model} · {row.action} · {row.photos} photos · {row.result}</p>
					<p>
						{row.reserved !== null ? 'Held ' + money(row.reserved) : money(row.cost)}
						· {row.input_tokens ?? '–'} in · {row.output_tokens ?? '–'} out · {row.elapsed_ms ??
							'–'} ms · Retry {row.attempt}
					</p>
					{#if row.draft && !draft}
						<button
							class="break-all text-left underline"
							disabled={loading}
							onclick={() => load(row.draft)}>Card {row.draft}</button
						>
					{/if}
				</div>
			{/each}
		</details>
	{/if}
</section>
