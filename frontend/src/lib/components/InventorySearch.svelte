<script lang="ts">
	import { stockLabel } from '$lib/utils/availability';
	import MoveSelection from './MoveSelection.svelte';
	import { SvelteURLSearchParams } from 'svelte/reactivity';
	import { onDestroy } from 'svelte';
	import { request } from '$lib/api/client';
	import { categoryLabel, inventorySchema, type InventorySchema } from '$lib/api/inventorySchema';
	import { getConfig } from '$lib/api/settings';
	import { tagStore } from '$lib/stores/tags.svelte';
	import { displayText, type DisplayLanguage } from '$lib/utils/itemLanguage';
	import { t, uiLanguage } from '$lib/stores/language.svelte';
	import Button from './Button.svelte';
	import ItemGallery from './ItemGallery.svelte';
	import StockActions from './StockActions.svelte';

	type Row = { id: string; name: string; state: string; depth: number };
	type Tree = { rows: Row[]; complete: boolean };
	type Item = {
		description?: string | null;
		photo_ids: string[];
		primary_photo_id: string | null;
		id: string;
		name: string;
		quantity: number;
		unit: string | null;
		fields: Record<string, string>;
		path: { id: string; name: string; progress: string | null }[];
		reviewed: boolean;
		source_note: string | null;
		link: string;
	};
	type Result = {
		items: Item[];
		by_unit: Record<string, number> | null;
		available_by_unit?: Record<string, number> | null;
		unknown_availability_records?: number | null;
		matched_records: number | null;
		complete: boolean;
		has_more: boolean | null;
		unreviewed_records: number | null;
		unknown_count_records: number | null;
	};
	type Filter = { field: string; mode: string; value: string; high: string; unit: string };
	const input =
		'mt-1 min-h-touch w-full min-w-0 rounded-lg border border-neutral-700 bg-neutral-900 px-3 text-body-sm text-neutral-100';
	const tr = (en: string, ru: string) => (uiLanguage.current === 'ru' ? ru : en);
	const controller = new AbortController();
	onDestroy(() => controller.abort());
	let opened = $state(false);
	let tree = $state<Tree>();
	let schema = $state<InventorySchema>();
	let home = $state('');
	let loading = $state(false);
	let busy = $state(false);
	let error = $state(false);
	let q = $state('');
	let category = $state('');
	let location = $state('');
	let review = $state('');
	let tags = $state<string[]>([]);
	let rules = $state<Filter[]>([]);
	let result = $state<Result>();
	let stale = $state(false);
	let mode = $state<DisplayLanguage>();
	let offset = $state(0);
	let parameters = '';
	const limit = 20;
	const native = $derived({
		serial_number: tr('Serial number', 'Серийный номер'),
		model_number: tr('Model', 'Модель'),
		manufacturer: tr('Manufacturer', 'Производитель'),
	});
	function status(state: string) {
		const labels: Record<string, string> = {
			not_started: tr('Not started', 'Не начато'),
			in_progress: tr('In progress', 'В работе'),
			needs_review: tr('Needs review', 'Нужна проверка'),
			complete: tr('Complete', 'Завершено'),
			recount_required: tr('Recount required', 'Нужен пересчёт'),
		};
		return labels[state] ?? tr('Unknown', 'Неизвестно');
	}
	async function load() {
		if (loading) return;
		loading = true;
		const signal = controller.signal;
		try {
			await Promise.allSettled([
				inventorySchema.load(signal).then((r) => {
					schema = r.schema;
				}),
				request<Tree>('/inventory/list_locations', { timeout: 65000, signal }).then((r) => {
					tree = r;
				}),
				getConfig().then((c) => {
					if (/^https?:\/\//i.test(c.homebox_url)) home = c.homebox_url.replace(/\/$/, '');
				}),
				tagStore.fetchTags(),
			]);
		} finally {
			loading = false;
		}
	}
	function params() {
		const p = new SvelteURLSearchParams();
		if (q.trim()) p.set('q', q.trim());
		if (location) p.set('location_id', location);
		if (category) p.set('category', category);
		if (review) p.set('reviewed', review);
		for (const tag of tags) p.append('tag', tag);
		const filters = [];
		for (const r of rules) {
			const value = r.value.trim();
			if (r.mode === 'unknown') p.append('unknown', r.field);
			else if (r.mode === 'exact') p.append('field', r.field + '=' + value);
			else
				filters.push({
					key: r.field,
					unit: r.unit || undefined,
					...(r.mode === 'range'
						? { minimum: value || undefined, maximum: r.high.trim() || undefined }
						: { values: value.split('|').map((v) => v.trim()) }),
				});
		}
		if (filters.length) p.set('filters', JSON.stringify(filters));
		return p.toString();
	}
	async function run(start = 0) {
		if (busy) return;
		busy = true;
		error = false;
		result = undefined;
		if (start === 0) parameters = params();
		const p = new SvelteURLSearchParams(parameters);
		p.set('offset', String(start));
		p.set('limit', String(limit));
		try {
			stale = false;
			result = await request<Result>('/inventory/search_items?' + p, {
				timeout: 65000,
				signal: controller.signal,
			});
			offset = start;
		} catch {
			error = true;
		} finally {
			busy = false;
		}
	}
</script>

<details
	class="mb-4 rounded-xl border border-neutral-700 bg-neutral-900/50 px-4 py-3 text-body-sm"
	ontoggle={(e) => {
		opened = e.currentTarget.open;
		if (opened && !tree) void load();
	}}
>
	<summary class="cursor-pointer font-medium text-neutral-100"
		>{tr('Search inventory', 'Поиск вещей')}</summary
	>
	{#if opened}
		<form
			class="mt-4 space-y-3"
			onsubmit={(e) => {
				e.preventDefault();
				void run();
			}}
			oninput={() => {
				result = undefined;
				error = false;
			}}
		>
			<fieldset disabled={busy} class="min-w-0 space-y-3">
				<label class="block"
					>{tr('Item or description', 'Название или описание')}<input
						class={input}
						type="search"
						maxlength="200"
						bind:value={q}
					/></label
				>
				<div class="grid gap-3 sm:grid-cols-2">
					<label class="min-w-0"
						>{tr('Room or container', 'Комната или коробка')}
						<select class={input} bind:value={location}>
							<option value="">{tr('All locations', 'Все места')}</option>
							{#each tree?.rows ?? [] as row (row.id)}<option value={row.id}
									>{'– '.repeat(row.depth)}{row.name} · {status(row.state)}</option
								>{/each}
						</select></label
					>
					<label class="min-w-0"
						>{tr('Category and subcategories', 'Категория и подкатегории')}
						<select class={input} bind:value={category}>
							<option value="">{tr('All categories', 'Все категории')}</option>
							{#if schema}{#each Object.keys(schema.categories) as key (key)}<option value={key}
										>{categoryLabel(schema, key)}</option
									>{/each}{/if}
						</select></label
					>
				</div>
				<details>
					<summary class="cursor-pointer text-primary-400"
						>{tr('Properties, tags and review', 'Свойства, метки и проверка')}</summary
					>
					<label class="mt-2 block"
						>{tr('Card review', 'Проверка карточки')}
						<select class={input} bind:value={review}
							><option value="">{tr('All cards', 'Все карточки')}</option>
							<option value="true">{tr('Reviewed', 'Проверено')}</option><option value="false"
								>{tr('Not reviewed', 'Без проверки')}</option
							></select
						></label
					>
					{#if tagStore.tags.length}<div class="my-3 flex flex-wrap gap-3">
							{#each tagStore.tags as tag (tag.id)}<label
									><input type="checkbox" bind:group={tags} value={tag.id} /> {tag.name}</label
								>{/each}
						</div>{/if}
					{#each rules as r, i (r)}
						{@const definition = schema?.fields[r.field]}
						<div class="my-3 space-y-2 rounded-lg border border-neutral-700 p-3">
							<label class="block"
								>{tr('Property', 'Свойство')}
								{i + 1}
								<select
									class={input}
									bind:value={r.field}
									onchange={() => {
										r.mode = 'exact';
										r.value = '';
										r.high = '';
										r.unit = '';
									}}
								>
									{#each Object.entries(native) as [key, label] (key)}<option value={key}
											>{label}</option
										>{/each}
									{#if schema}{#each Object.entries(schema.fields) as [key, f] (key)}{#if !f.archived && !(key in native)}<option
													value={key}>{f.label}{f.unit ? ' · ' + f.unit : ''}</option
												>{/if}{/each}{/if}
								</select></label
							>
							<label class="block"
								>{tr('Condition', 'Условие')}
								<select class={input} bind:value={r.mode}>
									<option value="exact">{tr('Exact value', 'Точное значение')}</option>
									<option value="unknown">{tr('Unknown', 'Неизвестно')}</option>
									{#if definition}<option value="set">{tr('One of', 'Одно из')}</option>
										{#if ['decimal', 'integer'].includes(definition.kind)}<option value="range"
												>{tr('Range', 'Диапазон')}</option
											>{/if}{/if}
								</select></label
							>
							{#if r.mode !== 'unknown'}
								<label class="block"
									>{r.mode === 'range'
										? tr('Minimum', 'От')
										: r.mode === 'set'
											? tr('Values separated by |', 'Значения через |')
											: tr('Value', 'Значение')}
									<input
										class={input}
										required={r.mode !== 'range'}
										maxlength="500"
										bind:value={r.value}
									/></label
								>
								{#if r.mode === 'range'}<label class="block"
										>{tr('Maximum', 'До')}<input
											class={input}
											maxlength="100"
											bind:value={r.high}
										/></label
									>{/if}
								{#if definition?.unit && r.mode !== 'exact' && schema}
									<label class="block"
										>{tr('Measurement unit', 'Единица измерения')}<select
											class={input}
											bind:value={r.unit}
										>
											<option value="">{definition.unit}</option>
											{#each Object.entries(schema.units) as [id, unit] (id)}
												{#if id !== definition.unit && unit.dimension === schema.units[definition.unit]?.dimension}<option
														value={id}>{unit.label}</option
													>{/if}
											{/each}</select
										></label
									>
								{/if}{/if}
							<button
								type="button"
								class="min-h-touch text-primary-400"
								onclick={() => {
									rules.splice(i, 1);
									result = undefined;
								}}>{tr('Remove filter', 'Убрать фильтр')}</button
							>
						</div>
					{/each}
					<button
						type="button"
						class="min-h-touch text-primary-400"
						disabled={rules.length >= 16}
						onclick={() => {
							rules.push({ field: 'serial_number', mode: 'exact', value: '', high: '', unit: '' });
							result = undefined;
						}}>{tr('Add filter', 'Добавить фильтр')}</button
					>
				</details>
				{#if loading}<p role="status">{tr('Reading locations…', 'Загружаю места хранения…')}</p>
				{:else if !tree?.complete || !schema}<p role="alert">
						{tr('Some filters are unavailable.', 'Часть фильтров недоступна.')}
						<button type="button" class="text-primary-400" onclick={load}
							>{tr('Retry', 'Повторить')}</button
						>
					</p>{/if}
				<Button type="submit" full disabled={busy}>{tr('Find items', 'Найти вещи')}</Button>
			</fieldset>
		</form>
		{#if busy}<p role="status">{tr('Reading inventory…', 'Ищу в каталоге…')}</p>{/if}
		{#if error}<p role="alert">
				{tr(
					'Check the filters and connection. Try again.',
					'Проверьте фильтры и подключение. Повторите поиск.'
				)}
			</p>{/if}
		{#if result}
			<label class="mt-4 block"
				>{t('Show item text in')}
				<select
					class={input}
					value={mode ?? uiLanguage.current}
					onchange={(e) => (mode = e.currentTarget.value as DisplayLanguage)}
				>
					<option value="ru">Русский</option><option value="en">English</option><option value="both"
						>{t('Both languages')}</option
					>
				</select></label
			>
			<div class="mt-4 space-y-3 wrap-break-word">
				{#if result.complete && !stale}
					<p class="font-medium text-neutral-100" role="status">
						{tr('Records', 'Записей')} · {result.matched_records}{#each Object.entries(result.by_unit ?? {}) as [unit, n] (unit)}
							· {n} {unit}{/each}
					</p>
					{#if result.available_by_unit}
						<p>
							{tr(
								'Confirmed available',
								'Подтверждено в наличии'
							)}{#each Object.entries(result.available_by_unit) as [unit, n] (unit)}
								· {n} {unit}{:else}
								· 0{/each}
						</p>
						{#if result.unknown_availability_records}<p>
								{tr('Availability unknown', 'Доступность неизвестна')} · {result.unknown_availability_records}
							</p>{/if}
					{/if}
					{#if result.unreviewed_records || result.unknown_count_records}<p>
							{tr('Without a verified count', 'Без проверенного количества')} · {(result.unreviewed_records ??
								0) + (result.unknown_count_records ?? 0)}
						</p>{/if}
				{:else}<p role="alert">
						{tr(
							'Incomplete results. Do not use these counts.',
							'Результат неполный. Итоговое количество неизвестно.'
						)}
					</p>{/if}
				<p class="text-neutral-400">
					{tr(
						'Only recorded items are shown. Unchecked areas may contain more.',
						'Здесь только внесённые вещи. В непроверенных местах могут быть и другие.'
					)}
				</p>
				{#if result.complete && result.items.length > 1}
					{#key result}<MoveSelection
							rows={result.items}
							places={tree?.rows ?? []}
							refresh={() => run(offset)}
							unclear={() => (stale = true)}
						/>{/key}
				{/if}
				{#each result.items as item (item.id)}
					{@const text = displayText(
						{ name: item.name, description: item.description, custom_fields: item.fields },
						mode ?? uiLanguage.current,
						uiLanguage.current
					)}
					<article
						data-item-id={item.id}
						class="space-y-1 rounded-lg border border-neutral-700 p-3"
					>
						<h3 class="font-medium text-neutral-100">{text.name}</h3>
						{#if text.otherName}<p class="font-medium text-neutral-300">{text.otherName}</p>{/if}
						{#if text.description}<p>{text.description}</p>{/if}
						{#if text.otherDescription}<p>{text.otherDescription}</p>{/if}
						<p>
							{item.path
								.slice(0, -1)
								.map((node) => node.name + ' · ' + status(node.progress ?? ''))
								.join(' / ')}
						</p>
						<p>
							{item.reviewed ? tr('Reviewed', 'Проверено') : tr('Not reviewed', 'Без проверки')} · {item.quantity}
							{item.unit ?? '?'}
						</p>
						{#if item.photo_ids?.length}{#key item}<ItemGallery
									entity={item.id}
									ids={item.photo_ids}
									primary={item.primary_photo_id}
								/>{/key}{/if}
						<StockActions
							entity={item.id}
							places={tree?.rows ?? []}
							changed={() => {
								void run(offset);
							}}
							unclear={() => (stale = true)}
						/>
						{#if item.fields['domovoy.stock.v1']}<p>
								{stockLabel(item.fields['domovoy.stock.v1'], uiLanguage.current)}
							</p>{/if}
						{#if item.source_note}<p>{tr('Source', 'Источник')} · {item.source_note}</p>{/if}
						{#if item.fields.serial_number}<p>{item.fields.serial_number}</p>{/if}
						{#if home}<a
								class="text-primary-400"
								href={home + item.link}
								target="_blank"
								rel="noopener noreferrer">{tr('Open in Homebox', 'Открыть в Homebox')}</a
							>{/if}
					</article>
				{/each}
				<div class="flex gap-2">
					{#if offset > 0}<Button
							variant="secondary"
							onclick={() => run(Math.max(0, offset - limit))}>{tr('Previous', 'Назад')}</Button
						>{/if}
					{#if result.has_more}<Button variant="secondary" onclick={() => run(offset + limit)}
							>{tr('Next', 'Далее')}</Button
						>{/if}
				</div>
			</div>
		{/if}
	{/if}
</details>
