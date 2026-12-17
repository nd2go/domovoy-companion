<script lang="ts">
	import { uiLanguage } from '$lib/stores/language.svelte';
	import type { DeepReadonly, ReviewItem } from '$lib/types';
	import type { ReviewEditor } from '$lib/services/reviewEditor.svelte';
	import { onDestroy } from 'svelte';
	const tr = (en: string, ru: string) => (uiLanguage.current === 'ru' ? ru : en);
	let {
		editor,
		item,
		images,
		update,
	}: {
		editor: ReviewEditor;
		item: DeepReadonly<ReviewItem>;
		images: File[];
		update: (values: Partial<ReviewItem>) => void;
	} = $props();
	const labels = {
		manufacturer: ['Manufacturer', 'Производитель'],
		model_number: ['Model number', 'Модель'],
		serial_number: ['Serial number', 'Серийный номер'],
		description: ['Description', 'Описание'],
		notes: ['Notes', 'Заметки'],
	} as const;
	type Key = keyof typeof labels;
	type Suggestion = { key: Key; value: string };
	let result = $state<Suggestion[] | null>(null);
	let properties = $state<{ key: string; label: string; value: string }[]>([]);
	let source = $state<File | null>(null);
	let crop = $state<string | undefined>();
	let active = true;
	onDestroy(() => (active = false));

	function fileFromCrop(value: string) {
		const prefix = 'data:image/jpeg;base64,';
		if (!value.startsWith(prefix) || value.length > 3_000_000) throw new Error('Invalid crop');
		const bytes = Uint8Array.from(atob(value.slice(prefix.length)), (c) => c.charCodeAt(0));
		return new File([bytes], 'crop.jpg', { type: 'image/jpeg' });
	}
	async function review(file: File, useCrop = false) {
		if (editor.isProcessing) return;
		result = null;
		source = file;
		crop = useCrop ? item.customThumbnail : undefined;
		const id = item.reviewId;
		let selected = file;
		if (useCrop) {
			try {
				selected = fileFromCrop(crop ?? '');
			} catch {
				result = [];
				return;
			}
		}
		await editor.correct(
			item,
			selected,
			'Read only the visible marking in this one image. Preserve unrelated information. Leave unreadable information unknown.',
			() =>
				active &&
				id === item.reviewId &&
				images.includes(file) &&
				(!useCrop || item.customThumbnail === crop),
			(values) => {
				result = [];
				const typed = values.inventory_suggestion?.properties ?? [];
				const markings = Object.fromEntries(typed.map((row) => [row.key ?? row.label, row.value]));
				properties = Object.entries({ ...values.custom_fields, ...markings })
					.filter(
						([name, value]) =>
							typeof value === 'string' && value.trim() && item.custom_fields?.[name] !== value
					)
					.slice(0, 32)
					.map(([key, value]) => ({
						key,
						value,
						label: typed.find((row) => (row.key ?? row.label) === key)?.label ?? key,
					}));
				for (const key of Object.keys(labels) as Key[]) {
					const value = values[key]?.trim();
					if (value && value !== item[key]?.trim()) result.push({ key, value });
				}
			},
			() => item.tag_ids,
			{ detailOnly: true }
		);
	}
</script>

{#if images.length}
	<details class="mt-2 rounded-lg border border-neutral-700 p-3 text-body-sm">
		<summary class="cursor-pointer text-neutral-200"
			>{tr('Recheck one photo', 'Проверить отдельный снимок')}</summary
		>
		<p class="mt-2 text-caption text-neutral-300">
			{tr(
				'Sends one image to the selected model. API charges may apply. Review each suggestion before use.',
				'Выбранной модели уйдёт один снимок. API может списать плату. Каждую подсказку можно проверить отдельно.'
			)}
		</p>
		<div class="flex flex-wrap gap-2">
			{#if item.customThumbnail && images[item.thumbnailTransform?.sourceImageIndex ?? 0]}
				<button
					type="button"
					class="min-h-touch text-primary-300"
					onclick={() => review(images[item.thumbnailTransform?.sourceImageIndex ?? 0], true)}
					>{tr('Read crop only', 'Прочитать только фрагмент')}</button
				>
			{/if}
			{#each images as image, i (image)}
				<button
					type="button"
					class="min-h-touch rounded-lg bg-neutral-800 px-3 text-primary-300"
					onclick={() => review(image)}>{tr('Read photo', 'Прочитать снимок')} {i + 1}</button
				>
			{/each}
		</div>
		{#if result && source && images.includes(source) && (!crop || item.customThumbnail === crop)}
			<div class="space-y-2 wrap-break-word" aria-live="polite">
				{#each result as row (row.key)}
					<p>{tr(labels[row.key][0], labels[row.key][1])} · {row.value}</p>
					{#if !item[row.key]?.trim()}
						<button
							type="button"
							class="min-h-touch text-primary-300"
							onclick={() => {
								if (!item[row.key]?.trim()) update({ [row.key]: row.value });
								result = result?.filter((v) => v.key !== row.key) ?? null;
							}}>{tr('Use', 'Принять')} {tr(labels[row.key][0], labels[row.key][1])}</button
						>
					{:else}<p class="text-caption text-neutral-400">
							{tr('Your entry is unchanged.', 'Ваше значение сохранено.')}
						</p>{/if}
				{:else}
					{#if !properties.length}<p>{tr('No new suggestions.', 'Новых подсказок нет.')}</p>{/if}
				{/each}
				{#if properties.length}
					<p class="text-caption text-neutral-300">
						{tr(
							'Check these values in the item properties.',
							'Сверьте эти значения в характеристиках вещи.'
						)}
					</p>
					{#each properties as row (row.key)}<p>{row.label} · {row.value}</p>{/each}
				{/if}
				<button type="button" class="min-h-touch text-primary-300" onclick={() => (result = null)}
					>{tr('Dismiss', 'Закрыть')}</button
				>
			</div>
		{/if}
	</details>
{/if}
