<script lang="ts">
	import { onDestroy } from 'svelte';
	import type { DeepReadonly, ReviewItem } from '$lib/types';
	import { uiLanguage } from '$lib/stores/language.svelte';
	import { request } from '$lib/api/client';
	const tr = (en: string, ru: string) => (uiLanguage.current === 'ru' ? ru : en);
	type Match = {
		id: string;
		name: string;
		path: string[];
		quantity: number;
		unit: string | null;
		matches: string[];
		conflicts: string[];
		allow_quantity: boolean;
	};
	type Stock = {
		name: string;
		parent: string | null;
		quantity: number;
		revision: number;
		fingerprint: string;
		history: { status: string; request: { operation_id: string } }[];
	};
	let {
		item,
		skip,
		confirmNew,
		busy = $bindable(false),
	}: {
		item: DeepReadonly<ReviewItem>;
		skip: () => Promise<void>;
		confirmNew: () => Promise<void>;
		busy?: boolean;
	} = $props();
	const css =
		'min-h-touch rounded-lg border border-neutral-600 px-2 text-primary-300 disabled:opacity-50';
	const controller = new AbortController();
	onDestroy(() => controller.abort());
	let result = $state<{ items: Match[]; more: boolean }>();
	let selected = $state<Match>();
	let current = $state<Stock>();
	let quantity = $state<number>();
	let message = $state('');
	let decision = $state<'existing' | 'quantity' | 'another' | 'different'>();
	const fields = $derived<Record<string, string>>({
		name: tr('Name', 'Название'),
		manufacturer: tr('Manufacturer', 'Производитель'),
		serial_number: tr('Serial number', 'Серийный номер'),
		model_number: tr('Model', 'Модель'),
		asset_id: tr('Asset ID', 'Инвентарный номер'),
	});
	function labels(keys: string[]) {
		return keys
			.map((k) => (Object.hasOwn(fields, k) ? fields[k] : k.replace(/^property:/, '')))
			.join(', ');
	}
	function reset() {
		selected = undefined;
		current = undefined;
		decision = undefined;
		message = '';
	}
	async function check() {
		if (busy) return;
		reset();
		result = undefined;
		busy = true;
		const { name, serial_number, asset_id, model_number, manufacturer } = item;
		try {
			result = await request<{ items: Match[]; more: boolean }>('/inventory/possible_matches', {
				method: 'POST',
				signal: controller.signal,
				timeout: 65000,
				body: JSON.stringify({
					name,
					serial_number,
					asset_id,
					model_number,
					manufacturer,
					properties: item.custom_fields ?? {},
				}),
			});
		} catch {
			message = tr(
				'Comparison incomplete. Check the item details and try again.',
				'Не удалось сравнить все вещи. Проверьте карточку и повторите.'
			);
		} finally {
			busy = false;
		}
	}
	const path = (row: Match) => '/inventory/stock/' + encodeURIComponent(row.id);
	async function choose(row: Match) {
		if (busy) return;
		reset();
		busy = true;
		try {
			const stock = await request<Stock>(path(row), { signal: controller.signal });
			if (
				stock.history.some((h) => h.request.operation_id === item.reviewId) ||
				stock.history[0]?.status === 'uncertain'
			)
				throw new Error();
			if (stock.quantity !== row.quantity || stock.name !== row.name) throw new Error();
			selected = row;
			current = stock;
			quantity = stock.quantity + item.quantity;
			decision = 'quantity';
		} catch {
			message = tr(
				'Check this item and its stock history in search first.',
				'Сначала проверьте вещь и журнал остатков в поиске.'
			);
		} finally {
			busy = false;
		}
	}
	async function apply() {
		if (
			busy ||
			!current ||
			!selected ||
			!item.reviewId ||
			!Number.isSafeInteger(quantity) ||
			quantity == null ||
			quantity < 0 ||
			quantity === current.quantity
		)
			return;
		busy = true;
		const operation_id = item.reviewId;
		try {
			const receipt = await request<{ status: string }>(path(selected), {
				method: 'POST',
				signal: controller.signal,
				body: JSON.stringify({
					operation_id,
					revision: current.revision,
					fingerprint: current.fingerprint,
					action: 'recount',
					amount: quantity,
					comment: 'Inventory review',
				}),
			});
			if (receipt.status !== 'confirmed') throw new Error();
			await skip();
		} catch {
			reset();
			result = undefined;
			message = tr(
				'Check stock history before continuing. This review cannot add a second time.',
				'Проверьте журнал остатков. Повторное начисление для этой проверки заблокировано.'
			);
		} finally {
			busy = false;
		}
	}
</script>

<div class="space-y-2 rounded-lg border border-neutral-700 p-3 text-body-sm wrap-break-word">
	<button class="min-h-touch text-primary-300" type="button" onclick={check}
		>{tr('Check for matches', 'Найти похожие вещи')}</button
	>
	{#if busy}<p role="status">{tr('Checking inventory…', 'Проверяем каталог…')}</p>{/if}
	{#if message}<p role="alert">{message}</p>{/if}
	{#if result}
		{#each result.items as row (row.id)}
			<section class="space-y-1 rounded-lg bg-neutral-800 p-3" data-candidate={row.id}>
				<p class="font-medium">
					{row.name} · {row.quantity}
					{row.unit ?? '?'} · {row.id.slice(0, 8)}
				</p>
				<p>{row.path.join(' / ')}</p>
				<p>{tr('Matches', 'Совпадает')} · {labels(row.matches)}</p>
				{#if row.conflicts.length}<p>
						{tr('Different', 'Отличается')} · {labels(row.conflicts)}
					</p>{/if}
				<div class="flex flex-wrap gap-2">
					<button
						class={css}
						type="button"
						onclick={() => {
							reset();
							selected = row;
							decision = 'existing';
						}}>{tr('Existing item', 'Уже есть')}</button
					>
					{#if row.allow_quantity && item.reviewId && (!item.custom_fields?.quantity_unit || item.custom_fields.quantity_unit === row.unit)}
						<button class={css} type="button" onclick={() => choose(row)}
							>{tr('Change quantity', 'Изменить количество')}</button
						>
					{/if}
				</div>
				{#if selected?.id === row.id}
					<p class="text-caption">
						{tr('No new item or photos will be saved.', 'Новая вещь и фотографии не сохранятся.')}
					</p>
					{#if decision === 'existing'}
						<button type="button" class={css} onclick={skip}
							>{tr('Confirm existing item', 'Подтвердить существующую вещь')}</button
						>
					{:else if current}
						<label class="block"
							>{tr('New quantity', 'Новое количество')}<input
								class="block min-h-touch w-full rounded-lg bg-neutral-900 px-2"
								type="number"
								min="0"
								step="1"
								bind:value={quantity}
							/></label
						>
						<p>{current.parent ?? '—'} · {current.quantity} → {quantity ?? '—'}</p>
						<button
							type="button"
							class={css}
							disabled={quantity == null ||
								!Number.isSafeInteger(quantity) ||
								quantity < 0 ||
								quantity === current.quantity}
							onclick={apply}>{tr('Confirm new quantity', 'Подтвердить количество')}</button
						>
					{/if}
				{/if}
			</section>
		{:else}<p>{tr('No matching records found.', 'Совпадающих записей нет.')}</p>
		{/each}
		{#if result.more}<p>
				{tr('Showing the first 10 matches.', 'Показаны первые 10 совпадений.')}
			</p>{/if}
		<div class="flex flex-wrap gap-2">
			<button
				type="button"
				class={css}
				onclick={() => {
					reset();
					decision = 'another';
				}}>{tr('Another instance', 'Ещё один экземпляр')}</button
			>
			<button
				type="button"
				class={css}
				onclick={() => {
					reset();
					decision = 'different';
				}}>{tr('Different item', 'Другая вещь')}</button
			>
			<button
				type="button"
				class={css}
				onclick={() => {
					reset();
					result = undefined;
					message = tr(
						'Deferred. You can continue in this draft.',
						'Отложено. Можно продолжить в этом черновике.'
					);
				}}>{tr('Decide later', 'Решить позже')}</button
			>
		</div>
		{#if decision === 'another' || decision === 'different'}
			<p>
				{tr(
					'Keep a separate card. Review it in the summary before saving.',
					'Отдельная карточка. Проверьте её перед сохранением.'
				)}
			</p>
			<button type="button" class={css} onclick={confirmNew}
				>{decision === 'another'
					? tr('Confirm another instance', 'Подтвердить ещё один экземпляр')
					: tr('Confirm different item', 'Подтвердить другую вещь')}</button
			>
		{/if}
	{/if}
</div>
