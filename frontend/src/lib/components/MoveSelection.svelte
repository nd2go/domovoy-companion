<script lang="ts">
	import { onDestroy } from 'svelte';
	import { request } from '$lib/api/client';
	import { createUuidV4 } from '$lib/utils/uuid';
	import { uiLanguage } from '$lib/stores/language.svelte';
	type Place = { id: string; name: string };
	type Row = Place & { path: Place[]; quantity: number };
	type Snapshot = {
		name: string;
		parent_id: string | null;
		revision: number;
		fingerprint: string;
		quantity: number;
	};
	let {
		rows,
		places,
		refresh,
		unclear,
	}: { rows: Row[]; places: Place[]; refresh: () => void; unclear: () => void } = $props();
	const tr = (en: string, ru: string) => (uiLanguage.current === 'ru' ? ru : en);
	let selected = $state<string[]>([]);
	let destination = $state('');
	let busy = $state(false);
	let stopped = $state(false);
	let done = $state<string[]>([]);
	let comment = $state('');
	const controller = new AbortController();
	onDestroy(() => controller.abort());
	const choices = $derived(
		[...places, ...rows.filter((row) => !places.some((p) => p.id === row.id))].filter(
			(p) => !selected.includes(p.id)
		)
	);
	const picks = $derived(rows.filter((row) => selected.includes(row.id)));
	const valid = $derived(
		picks.length > 0 &&
			choices.some((p) => p.id === destination) &&
			!picks.some(
				(row) =>
					row.path.at(-2)?.id === destination ||
					row.path.slice(0, -1).some((p) => selected.includes(p.id))
			)
	);
	const css = 'block w-full min-w-0 rounded-lg bg-neutral-900 px-2 py-2';
	async function move() {
		if (!valid || busy || stopped) return;
		busy = true;
		const { signal } = controller;
		try {
			const operations = [];
			for (const item of picks) {
				const path = '/inventory/stock/' + encodeURIComponent(item.id);
				const check = await request<Snapshot>(path, { signal });
				if (
					check.name !== item.name ||
					check.quantity !== item.quantity ||
					check.parent_id !== (item.path.at(-2)?.id ?? null)
				)
					throw new Error('Review changed items');
				operations.push({
					path,
					id: item.id,
					body: JSON.stringify({
						action: 'move',
						parent_id: destination,
						revision: check.revision,
						fingerprint: check.fingerprint,
						operation_id: createUuidV4(),
						comment,
					}),
				});
			}
			for (const op of operations) {
				const result = await request<{ status: string }>(op.path, {
					method: 'POST',
					body: op.body,
					signal,
				});
				if (result.status !== 'confirmed') throw new Error('Check this move');
				done.push(op.id);
			}
			refresh();
		} catch {
			if (signal.aborted) return;
			stopped = true;
			unclear();
		} finally {
			busy = false;
		}
	}
</script>

<details class="rounded-lg bg-neutral-800 p-3">
	<summary class="cursor-pointer text-primary-300"
		>{tr('Move selected items', 'Переместить выбранные вещи')}</summary
	>
	<fieldset class="mt-2 min-w-0 space-y-3" disabled={busy || stopped}>
		<p>
			{tr(
				'Choose items on this page. Select a box once to move all its contents.',
				'Выберите вещи на странице. Чтобы переместить всё содержимое, отметьте только коробку.'
			)}
		</p>
		{#each rows as row (row.id)}
			<label class="block"
				><input type="checkbox" value={row.id} bind:group={selected} />
				{row.path.map((p) => p.name).join(' / ')} · {row.id.slice(0, 8)}{done.includes(row.id)
					? ' ✓'
					: ''}</label
			>
		{/each}
		<label class="block"
			>{tr('Move selection to', 'Переместить в')}<select class={css} bind:value={destination}>
				<option value="">—</option>
				{#each choices as place (place.id)}<option value={place.id}
						>{place.name} · {place.id.slice(0, 8)}</option
					>{/each}
			</select></label
		>
		<label class="block"
			>{tr('Movement comment', 'Комментарий к переносу')}<input
				class={css}
				maxlength="512"
				bind:value={comment}
			/></label
		>
		<button
			type="button"
			class="min-h-touch text-primary-300 disabled:opacity-50"
			disabled={!valid}
			onclick={move}>{tr('Confirm move', 'Подтвердить перенос')} · {picks.length}</button
		>
	</fieldset>
	{#if stopped}
		<p role="alert">
			{tr('Confirmed moves', 'Подтверждённые перемещения')} · {done.length} / {picks.length}. {tr(
				'Refresh and check the stock history before continuing.',
				'Обновите список и сверьте журнал перед продолжением.'
			)}
		</p>
		<button type="button" class="min-h-touch underline" onclick={refresh}
			>{tr('Refresh items', 'Обновить список')}</button
		>
	{/if}
</details>
