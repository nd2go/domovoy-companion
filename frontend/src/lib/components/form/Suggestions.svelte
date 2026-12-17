<script lang="ts">
	import {
		definitionId,
		inventorySchema,
		type InventoryState,
		type InventorySchema,
	} from '$lib/api/inventorySchema';
	import { countUnits } from '$lib/utils/count';
	import type { DeepReadonly, ReviewItem, InventorySuggestion } from '$lib/types';

	let {
		item,
		suggestion,
		registry,
		apply,
		disabled,
	}: {
		item: DeepReadonly<ReviewItem>;
		suggestion: DeepReadonly<InventorySuggestion>;
		registry: InventoryState;
		apply: (updates: Partial<ReviewItem>, state?: InventoryState) => void;
		disabled: boolean;
	} = $props();

	let proposedUnit = $derived(countUnits.find(([code]) => code === suggestion.quantity_unit));
	let selected = $state<number[]>([]);
	let busy = $state(false);
	let error = $state('');
	let preview = $state.raw<{
		schema: InventorySchema;
		changes: Partial<ReviewItem>;
		target: DeepReadonly<ReviewItem>;
	} | null>(null);
	let stale = $derived(
		suggestion.revision !== registry.revision ||
			(item.schema_revision !== undefined && item.schema_revision !== registry.revision)
	);
	let additions = $derived(
		!suggestion.category_id || selected.some((i) => !suggestion.properties[i]?.key)
	);
	let mounted = true;
	$effect(() => () => {
		mounted = false;
	});

	async function accept(template: boolean) {
		if (stale || busy) return;
		const target = item;
		const revision = registry.revision;
		busy = true;
		error = '';
		try {
			const schema = structuredClone($state.snapshot(registry.schema));
			let category = suggestion.category_id;
			const fields: Record<string, string> = { ...item.custom_fields };
			if (!category && template) {
				category = definitionId();
				schema.categories[category] = {
					label: suggestion.category,
					parent: null,
					fields: [],
					blocks: [],
				};
			}
			if (category) {
				if (!schema.categories[category] || schema.categories[category].archived)
					throw new Error('Review the category before accepting.');
				if (item.category_id && item.category_id !== category)
					throw new Error('Clear the current category before replacing it.');
				fields.inventory_category = category;
				if (!proposedUnit) fields.quantity_unit ??= 'pcs';
			} else {
				if (fields.category_note && fields.category_note !== suggestion.category)
					throw new Error('Keep or clear the current category note first.');
				fields.category_note = suggestion.category;
			}
			if (proposedUnit) fields.quantity_unit ??= proposedUnit[0];
			for (const index of selected) {
				const entry = suggestion.properties[index];
				let key = entry.key;
				if (!key && template && category) {
					key = definitionId();
					schema.fields[key] = { label: entry.label, kind: 'text' };
					schema.categories[category].fields.push(key);
				}
				key ??= entry.label;
				if (
					[
						'__proto__',
						'constructor',
						'prototype',
						'reviewed_at',
						'source_note',
						'inventory_category',
						'quantity_unit',
					].includes(key) ||
					/^domovoy[._]/iu.test(key) ||
					(!entry.key && !template && Object.hasOwn(schema.fields, key))
				)
					throw new Error('Use a different property name.');
				if (fields[key] && fields[key] !== entry.value)
					throw new Error('Keep or clear the current value for ' + entry.label + ' first.');
				fields[key] = entry.value;
			}
			if (!fields.source_note?.trim()) fields.source_note = suggestion.source_note;
			const changes: Partial<ReviewItem> = {
				...(category ? { category_id: category } : {}),
				inventory_suggestion: null,
				custom_fields: fields,
				schema_revision: revision,
			};
			if (template) {
				await inventorySchema.preview(schema, revision);
				if (mounted && target === item && revision === registry.revision)
					preview = { schema, changes, target };
			} else {
				await inventorySchema.values(
					revision,
					category ?? item.category_id ?? null,
					fields,
					item.inputUnits ?? {}
				);
				if (mounted && target === item && revision === registry.revision) apply(changes);
			}
		} catch (e) {
			if (mounted && item === target)
				error = e instanceof Error ? e.message : 'Cannot verify these values.';
		} finally {
			busy = false;
		}
	}

	async function confirmTemplate() {
		if (!preview || busy || stale || preview.target !== item) return;
		const plan = preview;
		busy = true;
		try {
			const result = await inventorySchema.apply(plan.schema, registry.revision);
			if (mounted && plan.target === item)
				apply({ ...plan.changes, schema_revision: result.revision }, result);
		} catch (e) {
			if (mounted) error = e instanceof Error ? e.message : 'Cannot update the template.';
		} finally {
			busy = false;
		}
	}
</script>

<fieldset
	class="space-y-3 rounded-xl border border-primary-500/30 p-3 text-body-sm"
	disabled={disabled || busy}
>
	<legend class="px-1 text-primary-400">AI suggestions</legend>
	<p class="wrap-break-word font-semibold">
		{suggestion.category_id ? 'Category' : 'New category'} · {suggestion.category}
	</p>
	<p class="wrap-break-word text-neutral-300">{suggestion.source_note}</p>
	{#if proposedUnit}
		<p>
			Count unit · {proposedUnit[1]}{#if item.custom_fields?.quantity_unit && item.custom_fields.quantity_unit !== proposedUnit[0]}
				(keep your current unit){/if}
		</p>
	{/if}
	{#if stale}<p role="alert">Definitions changed. Check this item again.</p>{:else}
		{#each suggestion.properties as row, i (row)}
			<label class="flex items-start gap-2"
				><input
					class="mt-1 size-4 shrink-0"
					type="checkbox"
					disabled={preview?.target === item}
					value={i}
					bind:group={selected}
				/><span class="wrap-anywhere">{row.label} · {row.value} ({row.evidence})</span></label
			>
		{/each}
		{#if preview && preview.target === item}
			<p>Change the template for future items in {suggestion.category}?</p>
			<button type="button" class="rounded bg-primary-600 px-3 py-2" onclick={confirmTemplate}
				>Confirm template change</button
			>
			<button type="button" class="rounded px-3 py-2" onclick={() => (preview = null)}
				>Cancel</button
			>
		{:else}
			<button type="button" class="rounded bg-primary-600 px-3 py-2" onclick={() => accept(false)}
				>Use for this item</button
			>
			{#if additions}<button
					type="button"
					class="rounded border border-neutral-600 px-3 py-2"
					onclick={() => accept(true)}>Preview template change</button
				>{/if}
		{/if}
	{/if}
	<button
		type="button"
		class="rounded px-3 py-2"
		onclick={() => apply({ inventory_suggestion: null })}>Dismiss suggestions</button
	>
	{#if error}<p role="alert" class="text-error-400">{error}</p>{/if}
</fieldset>
