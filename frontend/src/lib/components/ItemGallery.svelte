<script lang="ts">
	import { request, requestBlobUrl } from '$lib/api/client';
	import { roles, type PhotoRole } from '$lib/utils/photoRoles';
	import { uiLanguage } from '$lib/stores/language.svelte';
	import { onDestroy, untrack } from 'svelte';
	const tr = (en: string, ru: string) => (uiLanguage.current === 'ru' ? ru : en);
	type View = { id: string; role: PhotoRole };
	type Gallery = { primary: string | null; photos: View[] };
	let { entity, ids, primary }: { entity: string; ids: string[]; primary: string | null } =
		$props();
	const path = $derived('/inventory/gallery/' + encodeURIComponent(entity));
	let cover = $state(untrack(() => primary));
	let views = $state<View[]>([]);
	let expanded = $state(false);
	let busy = $state(false);
	let warning = $state(false);
	const controller = new AbortController();
	onDestroy(() => controller.abort());

	async function check(requested?: string) {
		busy = true;
		warning = false;
		try {
			if (requested) {
				try {
					await request(path + '/cover', {
						method: 'PUT',
						body: JSON.stringify({ attachment_id: requested, previous: cover }),
						signal: controller.signal,
					});
				} catch {
					// The update might have reached Homebox. Read the actual cover before any further choice.
				}
			}
			const current = await request<Gallery>(path, { signal: controller.signal });
			views = current.photos;
			cover = current.primary;
			warning = !!requested && current.primary !== requested;
		} catch {
			warning = true;
			views = [];
		} finally {
			busy = false;
		}
	}

	function preview(node: HTMLImageElement, endpoint: string) {
		const abort = new AbortController();
		let revoke: (() => void) | undefined;
		const observer = new IntersectionObserver(([entry]) => {
			if (!entry.isIntersecting || abort.signal.aborted) return;
			observer.disconnect();
			void requestBlobUrl(endpoint, abort.signal)
				.then((result) => {
					if (abort.signal.aborted) {
						result.revoke();
						return;
					}
					revoke = result.revoke;
					node.src = result.url;
				})
				.catch(() => {
					node.alt = tr('Preview unavailable', 'Нет миниатюры');
				});
		});
		observer.observe(node);
		return {
			destroy() {
				observer.disconnect();
				abort.abort();
				revoke?.();
			},
		};
	}
</script>

<div class="space-y-2 py-2">
	{#if !expanded}
		{@const id = cover ?? ids[0]}
		{#key id}<button
				class="block text-left text-primary-300"
				type="button"
				onclick={() => {
					expanded = true;
					void check();
				}}
			>
				<img
					class="mb-1 size-24 rounded-lg bg-neutral-800 object-contain"
					use:preview={path + '/' + encodeURIComponent(id) + '/preview'}
					alt={tr('Cover', 'Обложка')}
				/>
				{tr('Photos', 'Фото')} · {views.length || ids.length}
			</button>{/key}
	{:else}
		<button
			type="button"
			class="min-h-touch text-primary-300"
			disabled={busy}
			onclick={() => (expanded = false)}>{tr('Close gallery', 'Закрыть галерею')}</button
		>
		{#if busy}<p>{tr('Checking photos…', 'Проверяем снимки…')}</p>{/if}
		{#if warning}<p role="alert">
				{tr('Check the current cover.', 'Проверьте текущую обложку.')}
				<button type="button" class="underline" disabled={busy} onclick={() => check()}
					>{tr('Refresh', 'Обновить')}</button
				>
			</p>{/if}
		<div class="grid grid-cols-2 gap-3 sm:grid-cols-3">
			{#each views as photo, i (photo.id)}
				<div class="min-w-0">
					<img
						class="aspect-square w-full rounded-lg bg-neutral-800 object-contain"
						use:preview={path + '/' + encodeURIComponent(photo.id) + '/preview'}
						alt={tr('Photo', 'Фото') + ' ' + (i + 1)}
					/>
					<p class="mt-1 text-caption text-neutral-300">
						{roles[photo.role][uiLanguage.current === 'ru' ? 1 : 0]}
					</p>
					<button
						type="button"
						class="min-h-touch text-left text-primary-300"
						disabled={busy || cover === photo.id}
						onclick={() => check(photo.id)}
						>{cover === photo.id
							? tr('★ Cover', '★ Обложка')
							: tr('Set as cover', 'На обложку')}</button
					>
				</div>
			{/each}
		</div>
	{/if}
</div>
