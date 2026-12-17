<script lang="ts">
	import { stockStates, stockLabel } from '$lib/utils/availability';
	const stateName = (state: string | null | undefined) => stockLabel(state, uiLanguage.current);
	let availability = $state('available');
	import { onDestroy } from 'svelte';
	import { request } from '$lib/api/client';
	import { createUuidV4 } from '$lib/utils/uuid';
	import { uiLanguage } from '$lib/stores/language.svelte';
	const tr = (en: string, ru: string) => (uiLanguage.current === 'ru' ? ru : en);
	type Place = { id: string; name: string };
	type Values = { availability?: string | null; quantity: number; parent_id: string | null };
	type Receipt = {
		split?: { target_id: string | null; parent_id: string; quantity: number };
		revision: number;
		request: { operation_id: string; action: string; comment: string };
		status: 'confirmed' | 'uncertain' | 'reconciled';
		before: Values;
		after: Values;
		observed?: Values;
		created_at: string;
	};
	type Stock = Values & {
		name: string;
		parent: string | null;
		revision: number;
		fingerprint: string;
		history: Receipt[];
	};
	let {
		entity,
		places,
		changed,
		unclear,
	}: { entity: string; places: Place[]; changed: () => void; unclear: () => void } = $props();
	const path = $derived('/inventory/stock/' + encodeURIComponent(entity));
	const controller = new AbortController();
	onDestroy(() => controller.abort());
	let data = $state<Stock>();
	let busy = $state(false);
	let message = $state('');
	let mode = $state('consume');
	let amount = $state<number | undefined>(1);
	let parent = $state('');
	let comment = $state('');
	let query = $state('');
	let matches = $state<Place[]>([]);
	const pending = $derived(data?.history[0]?.status === 'uncertain' ? data.history[0] : undefined);
	const lookupById = $derived.by(() => {
		return new Map([...matches, ...places].map((v) => [v.id, v]));
	});
	const destinations = $derived(
		Array.from(lookupById.values()).filter((v) => v.id !== entity && v.id !== data?.parent_id)
	);
	const destination = $derived(destinations.find((p) => p.id === parent));
	const after = $derived(
		mode === 'consume' || mode === 'split' ? (data?.quantity ?? 0) - (amount ?? 0) : amount
	);
	const valid = $derived(
		mode === 'availability'
			? data?.availability !== availability
			: mode === 'split'
				? !!destination &&
					amount != null &&
					Number.isSafeInteger(amount) &&
					amount > 0 &&
					(after ?? 0) > 0
				: mode === 'move'
					? !!destination
					: amount != null &&
						amount >= 0 &&
						after != null &&
						Number.isSafeInteger(after) &&
						after >= 0 &&
						after !== data?.quantity
	);
	const css = 'block w-full min-w-0 rounded-lg bg-neutral-900 px-2 py-2 text-neutral-100';
	const btn = 'min-h-touch rounded-lg bg-neutral-700 px-3 text-neutral-100 disabled:opacity-50';
	async function read() {
		busy = true;
		message = '';
		data = undefined;
		try {
			data = await request<Stock>(path, { signal: controller.signal });
			if (pending) unclear();
		} catch {
			message = tr('Could not read the item.', 'Не удалось получить карточку.');
		} finally {
			busy = false;
		}
	}
	async function lookup() {
		busy = true;
		message = '';
		parent = '';
		matches = [];
		try {
			const result = await request<{ items: { id: string; path: Place[] }[]; complete: boolean }>(
				'/inventory/search_items?q=' + encodeURIComponent(query.trim()) + '&limit=20',
				{ signal: controller.signal, timeout: 65000 }
			);
			if (!result.complete) throw new Error();
			matches = result.items.map((row) => ({
				id: row.id,
				name: row.path.map((p) => p.name).join(' / '),
			}));
			if (!matches.length) message = tr('No matching items.', 'Совпадений нет.');
		} catch {
			message = tr('Check the destination.', 'Проверьте место назначения.');
		} finally {
			busy = false;
		}
	}
	async function submit() {
		if (!data || busy || (!valid && !pending)) return;
		const event = pending;
		const check = {
			operation_id: event?.request.operation_id ?? createUuidV4(),
			revision: data.revision,
			fingerprint: data.fingerprint,
		};
		const body = event
			? check
			: {
					...check,
					action: mode,
					comment,
					...(mode === 'availability'
						? { availability_state: availability }
						: mode === 'move'
							? { parent_id: parent }
							: mode === 'split'
								? { amount, parent_id: parent }
								: { amount }),
				};
		busy = true;
		message = '';
		try {
			const response = await request<Receipt>(path + (event ? '/reconcile' : ''), {
				method: 'POST',
				body: JSON.stringify(body),
				signal: controller.signal,
			});
			if (response.status === 'uncertain') {
				unclear();
				await read();
			} else changed();
		} catch {
			if (controller.signal.aborted) return;
			unclear();
			await read();
			if (
				data?.history.some(
					(e) => e.request.operation_id === check.operation_id && e.status !== 'uncertain'
				)
			)
				changed();
			else
				message = tr(
					'Check the current values before another change.',
					'Проверьте текущее состояние перед следующим действием.'
				);
		} finally {
			busy = false;
		}
	}
	function location(id: string | null) {
		const place = id ? lookupById.get(id) : undefined;
		return place?.name ?? (id === data?.parent_id && data?.parent ? data.parent : (id ?? '—'));
	}
	function actionLabel(key: string) {
		const labels: Record<string, string> = {
			consume: tr('Use up', 'Списание'),
			availability: tr('Availability', 'Доступность'),
			split: tr('Split', 'Разделение'),
			move: tr('Move', 'Перемещение'),
			recount: tr('Recount', 'Пересчёт'),
		};
		return labels[key] ?? key;
	}
	function description(row: Values) {
		return (
			row.quantity +
			' · ' +
			location(row.parent_id) +
			(row.availability ? ' · ' + stateName(row.availability) : '')
		);
	}
</script>

<details
	class="mt-2 border-t border-neutral-700 pt-2"
	ontoggle={(e) => {
		if (e.currentTarget.open && !busy) void read();
	}}
>
	<summary class="cursor-pointer text-primary-300"
		>{tr('Stock and location', 'Остаток и место')}</summary
	>
	{#if busy}<p role="status">{tr('Checking…', 'Проверяем…')}</p>{/if}
	{#if message}<p role="alert">
			{message}
			<button type="button" class="underline" disabled={busy} onclick={read}
				>{tr('Refresh', 'Обновить')}</button
			>
		</p>{/if}
	{#if data}
		<fieldset class="mt-2 min-w-0 space-y-3 rounded-lg bg-neutral-800 p-3" disabled={busy}>
			<p>{data.name} · {description(data)}</p>
			{#if pending}
				{#if pending.split}
					<p role="alert">
						{tr(
							'Check both parts. Finish with the existing records. If no transfer exists, confirm the unchanged source.',
							'Сверьте обе части. Если перенос не состоялся, подтвердите исходный остаток. Запись повторно не создаётся.'
						)}
					</p>
					<p>
						{description(pending.before)} → {description(pending.after)} + {pending.split.quantity} ·
						{location(pending.split.parent_id)}
					</p>
					<button type="button" class={btn} onclick={submit}
						>{tr('Check and finish split', 'Сверить и завершить разделение')}</button
					>
				{:else}
					<p role="alert">
						{tr(
							'Unconfirmed change. Check Homebox. Nothing will be sent again.',
							'Результат не подтверждён. Сверьте с Homebox. Повторной записи не будет.'
						)}
					</p>
					<p>{description(pending.before)} → {description(pending.after)}</p>
					<button type="button" class={btn} onclick={submit}
						>{tr('Accept current values', 'Подтвердить текущее состояние')}</button
					>
				{/if}
			{:else}
				<label class="block"
					>{tr('Action', 'Действие')}
					<select class={css} bind:value={mode}
						><option value="consume">{tr('Use up', 'Списать')}</option><option value="recount"
							>{tr('Recount', 'Пересчитать')}</option
						><option value="move">{tr('Move', 'Переместить')}</option><option value="availability"
							>{tr('Availability', 'Доступность')}</option
						><option value="split">{tr('Split group', 'Разделить партию')}</option></select
					></label
				>
				{#if mode === 'availability'}
					<label class="block"
						>{tr('New status', 'Новый статус')}<select class={css} bind:value={availability}
							>{#each Object.keys(stockStates) as key (key)}<option value={key}
									>{stateName(key)}</option
								>{/each}</select
						></label
					>
				{:else if mode === 'move' || mode === 'split'}
					{#if mode === 'split'}
						<p>
							{tr(
								'For a group without a serial number. Original photos stay with the source.',
								'Для партии без серийного номера. Оригиналы останутся в исходной карточке.'
							)}
						</p>
						<label class="block"
							>{tr('Amount to move', 'Сколько переместить')}<input
								type="number"
								step="1"
								min="1"
								class={css}
								bind:value={amount}
							/></label
						>
					{/if}
					<label class="block"
						>{tr('Find a box', 'Найти коробку')}<input
							class={css}
							maxlength="150"
							bind:value={query}
						/></label
					>
					<button type="button" class={btn} disabled={!query.trim()} onclick={lookup}
						>{tr('Find destination', 'Найти место')}</button
					>
					<label class="block"
						>{tr('Destination', 'Куда')}<select class={css} bind:value={parent}
							><option value="">—</option>
							{#each destinations as d (d.id)}<option value={d.id}
									>{d.name} · {d.id.slice(0, 8)}</option
								>{/each}</select
						></label
					>
				{:else}
					<label class="block"
						>{mode === 'consume'
							? tr('Amount used', 'Сколько израсходовано')
							: tr('New quantity', 'Новое количество')}<input
							type="number"
							step="1"
							min="0"
							class={css}
							bind:value={amount}
						/></label
					>
				{/if}
				<label class="block"
					>{tr('Comment', 'Комментарий')}<input
						class={css}
						bind:value={comment}
						maxlength="512"
					/></label
				>
				{#if valid}<p>
						{#if mode === 'availability'}{stateName(data.availability)} → {stateName(availability)}
						{:else if mode === 'split'}{data.quantity} → {after} + {amount} · {destination?.name}
						{:else}{mode === 'move' ? data.parent : data.quantity} → {mode === 'move'
								? destination?.name
								: after}{/if}
					</p>{/if}
				<button type="button" class={btn} disabled={!valid} onclick={submit}
					>{tr('Confirm change', 'Подтвердить изменение')}</button
				>
			{/if}
		</fieldset>
		{#each data.history as row (row.revision)}
			<p class="mt-2 text-caption text-neutral-300">
				{row.created_at.slice(0, 10)} · {actionLabel(row.request.action)} · {description(
					row.before
				)} → {description(row.after)}
				{#if row.split}+ {row.split.quantity} · {location(row.split.parent_id)} · {row.split.target_id?.slice(
						0,
						8
					)}{/if}
				{row.request.comment}
				{#if row.observed}<br />{tr('Checked', 'Сверено')} · {description(row.observed)}{/if}
			</p>
		{/each}
	{/if}
</details>
