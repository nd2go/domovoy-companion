<script lang="ts">
	import { countUnits, contents, contentTotal, countError, unitOf } from '$lib/utils/count';

	let {
		fields,
		quantity,
		onChange,
	}: {
		fields?: Record<string, string> | null;
		quantity: number;
		onChange: (value: Record<string, string>) => void;
	} = $props();

	const unit = $derived(unitOf(fields));
	const known = $derived(countUnits.some(([code]) => code === unit));
	const total = $derived(contentTotal(fields, quantity));
	const error = $derived(countError(fields));

	function change(key: string, value: string) {
		const updated = { ...fields };
		if (value) updated[key] = value;
		else delete updated[key];
		onChange(updated);
	}
</script>

<div class="space-y-2">
	<label for="count-unit" class="label">Count unit</label>
	<select
		id="count-unit"
		class="input"
		value={unit}
		onchange={(e) => change('quantity_unit', e.currentTarget.value)}
	>
		<option value="">Unspecified</option>
		{#if unit && !known}<option value={unit}>{unit}</option>{/if}
		{#each countUnits as [code, label] (code)}
			<option value={code}>{label}</option>
		{/each}
	</select>
	{#if known || error}
		<details class="rounded-lg border border-neutral-700 p-3" open={!!error}>
			<summary class="cursor-pointer text-body-sm font-medium text-neutral-200"
				>Contents per unit (optional)</summary
			>
			<p class="mt-2 text-caption text-neutral-400">Leave unknown values blank.</p>
			<div class="mt-2 grid gap-2 sm:grid-cols-3">
				{#each contents as [key, label] (key)}
					<div>
						<label class="label" for={'count-' + key}>{label}</label>
						<input
							class="input"
							id={'count-' + key}
							type="text"
							inputmode={key === 'pieces_per_unit' ? 'numeric' : 'decimal'}
							maxlength="19"
							value={fields?.[key] ?? ''}
							oninput={(e) => change(key, e.currentTarget.value)}
						/>
					</div>
				{/each}
			</div>
		</details>
	{/if}
	{#if error}
		<p class="text-body-sm text-error-400" role="alert">{error}</p>
	{:else if total}
		<p class="text-body-sm text-neutral-300" aria-live="polite">Total contents {total}</p>
	{/if}
</div>
