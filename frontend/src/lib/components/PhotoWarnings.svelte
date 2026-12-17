<script lang="ts">
	import { untrack } from 'svelte';
	import { inspectViews, type Warning } from '$lib/utils/photoQuality';
	import type { PhotoRole } from '$lib/utils/photoRoles';
	import { uiLanguage } from '$lib/stores/language.svelte';
	let {
		images,
		roles,
		remove,
	}: { images: File[]; roles: readonly PhotoRole[]; remove: (i: number) => void } = $props();
	const labels = {
		light: ['Low light. Try a brighter spot.', 'Мало света. Снимите при более ярком освещении.'],
		blur: ['Few sharp edges. Focus on the item.', 'Мало чётких контуров. Наведите фокус на вещь.'],
		blocked: [
			'Check for glare or a blocked area. Try a different angle.',
			'Проверьте блики и перекрытые участки. Смените угол съёмки.',
		],
		small: [
			'Text may be too small. Add a close-up.',
			'Текст может быть мелким. Добавьте крупный план.',
		],
		duplicate: [
			'Repeated file. Keep one original before saving.',
			'Повтор файла. Оставьте один оригинал перед сохранением.',
		],
		unreadable: [
			'Preview unavailable. Check the original.',
			'Предпросмотр недоступен. Проверьте оригинал.',
		],
	} as const;
	let warnings = $state<{ index: number; reason: Warning }[]>([]);
	const ids = new WeakMap<File, number>();
	let next = 0;
	function identity(file: File) {
		if (!ids.has(file)) ids.set(file, ++next);
		return ids.get(file);
	}
	const signature = $derived(images.map((file, i) => identity(file) + '-' + roles[i]).join('.'));
	$effect(() => {
		void signature;
		const [files, current] = untrack(() => [[...images], [...roles]] as const);
		warnings = [];
		const controller = new AbortController();
		void inspectViews(files, current, controller.signal).then((result) => {
			if (!controller.signal.aborted) warnings = result;
		});
		return () => {
			controller.abort();
		};
	});
</script>

{#if warnings.length}
	<div
		class="mb-2 rounded-lg border border-neutral-600 p-3 text-caption text-neutral-200"
		aria-live="polite"
	>
		{#each warnings as warning (warning.index + '-' + warning.reason)}
			<p class="mb-1">
				{warning.index + 1} · {labels[warning.reason][uiLanguage.current === 'ru' ? 1 : 0]}
				{#if warning.reason === 'duplicate'}<button
						class="min-h-touch text-primary-300 underline"
						type="button"
						onclick={() => remove(warning.index)}
						>{uiLanguage.current === 'ru' ? 'Убрать повтор' : 'Remove repeat'}</button
					>{/if}
			</p>
		{/each}
		{#if warnings.some((w) => w.reason !== 'duplicate')}<button
				class="min-h-touch text-primary-300 underline"
				type="button"
				onclick={() => (warnings = warnings.filter((w) => w.reason === 'duplicate'))}
				>{uiLanguage.current === 'ru'
					? 'Оставить качество как есть'
					: 'Keep image quality as is'}</button
			>{/if}
	</div>
{/if}
