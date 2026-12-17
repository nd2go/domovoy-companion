<script lang="ts">
	import PhotoWarnings from './PhotoWarnings.svelte';
	import { roles, type PhotoRole } from '$lib/utils/photoRoles';
	import { uiLanguage } from '$lib/stores/language.svelte';
	const tr = (en: string, ru: string) => (uiLanguage.current === 'ru' ? ru : en);
	import { onMount } from 'svelte';
	import { slide } from 'svelte/transition';
	import { prefersReducedMotion } from 'svelte/motion';
	import { originalPhoto, validateCaptureImage } from '$lib/utils/validateCaptureImage';
	import { showToast } from '$lib/stores/ui.svelte';
	import { createObjectUrlManager } from '$lib/utils/objectUrl';
	import Camera from '@lucide/svelte/icons/camera';
	import Upload from '@lucide/svelte/icons/upload';
	import ChevronDown from '@lucide/svelte/icons/chevron-down';
	import ImageIcon from '@lucide/svelte/icons/image';
	import X from '@lucide/svelte/icons/x';
	import SquarePen from '@lucide/svelte/icons/square-pen';

	interface Props {
		images: File[];
		photoRoles?: readonly PhotoRole[];
		selected?: number;
		cropSource?: number;
		onRole?: (index: number, role: PhotoRole) => void;
		onCover?: (index: number | undefined) => void;
		customThumbnail?: string;
		onCustomThumbnailClear?: () => void;
		expanded: boolean;
		onToggle: () => void;
		/** Maximum file size in MB (default: 10) */
		maxFileSizeMb?: number;
		/** Maximum number of images (optional, no limit if not provided) */
		maxImages?: number;
	}

	let {
		images = $bindable(),
		photoRoles = [],
		selected = 0,
		cropSource = 0,
		onRole,
		onCover,
		customThumbnail,
		onCustomThumbnailClear,
		expanded,
		onToggle,
		maxFileSizeMb = 10,
		maxImages,
	}: Props = $props();

	let adding = $state(false);
	let disposed = false;
	let fileInput: HTMLInputElement;
	let cameraInput: HTMLInputElement;

	// Object URL manager for cleanup
	const urlManager = createObjectUrlManager();

	// Sync object URLs when images change (cleanup removed files only)
	$effect(() => {
		urlManager.sync(images);
	});

	// Validate props on mount and cleanup URLs on unmount
	onMount(() => {
		if (maxFileSizeMb <= 0) {
			throw new Error('maxFileSizeMb must be positive');
		}
		if (maxImages !== undefined && maxImages < 0) {
			throw new Error('maxImages must be non-negative');
		}
		return () => {
			disposed = true;
			urlManager.cleanup();
		};
	});

	async function handleAddImages(e: Event) {
		const input = e.target as HTMLInputElement;
		const files = Array.from(input.files ?? []);
		input.value = '';
		if (!files.length || adding) return;
		const before = images;
		if (maxImages !== undefined && before.length + files.length > maxImages) {
			showToast(`Maximum ${maxImages} images allowed`, 'warning');
			return;
		}
		adding = true;
		try {
			const added: File[] = [];
			for (const file of files) {
				added.push(await validateCaptureImage(file, maxFileSizeMb));
				if (disposed || before !== images) return;
			}
			images = [...before, ...added];
		} catch (error) {
			if (!disposed)
				showToast(error instanceof Error ? error.message : 'Unable to read this photo.', 'warning');
		} finally {
			adding = false;
		}
	}

	function downloadOriginal(file: File) {
		const source = originalPhoto(file);
		const link = document.createElement('a');
		link.href = URL.createObjectURL(source);
		link.download = source.name;
		link.click();
		setTimeout(() => URL.revokeObjectURL(link.href), 1000);
	}

	function removeImage(index: number) {
		images = images.filter((_, i) => i !== index);
		if (index === cropSource && customThumbnail && onCustomThumbnailClear) {
			onCustomThumbnailClear();
		}
	}

	function getThumbnailUrl(file: File, index: number): string {
		if (index === cropSource && customThumbnail) {
			return customThumbnail;
		}
		return urlManager.getUrl(file);
	}
</script>

<!-- Reusable snippet for Camera/Upload buttons to avoid duplication -->
{#snippet addPhotoButtons()}
	<div class="flex gap-2">
		<button
			type="button"
			class="flex flex-1 items-center justify-center gap-2 rounded-lg border border-dashed border-neutral-700/40 px-3 py-2.5 transition-all hover:border-primary-500/40 hover:bg-primary-500/5"
			disabled={adding}
			onclick={() => cameraInput.click()}
		>
			<Camera class="text-neutral-400" size={16} strokeWidth={1.5} />
			<span class="text-caption font-medium text-neutral-400">Camera</span>
		</button>
		<button
			type="button"
			class="flex flex-1 items-center justify-center gap-2 rounded-lg border border-dashed border-neutral-700/40 px-3 py-2.5 transition-all hover:border-primary-500/40 hover:bg-primary-500/5"
			disabled={adding}
			onclick={() => fileInput.click()}
		>
			<Upload class="text-neutral-400" size={16} strokeWidth={1.5} />
			<span class="text-caption font-medium text-neutral-400">Upload</span>
		</button>
	</div>
{/snippet}

<input
	type="file"
	accept="image/jpeg,image/png,image/jpg,image/webp,image/heic,image/heif"
	multiple
	bind:this={fileInput}
	onchange={handleAddImages}
	class="hidden"
/>
<input
	type="file"
	accept="image/jpeg,image/png,image/jpg,image/webp,image/heic,image/heif"
	capture="environment"
	multiple
	bind:this={cameraInput}
	onchange={handleAddImages}
	class="hidden"
/>

<div class="border-t border-neutral-700 pt-4">
	<button
		type="button"
		class="mb-3 flex w-full items-center gap-2 text-body-sm text-neutral-400 transition-colors hover:text-neutral-100"
		onclick={onToggle}
	>
		<ChevronDown
			class="transition-transform {expanded ? 'rotate-180' : ''}"
			size={16}
			strokeWidth={1.5}
		/>
		<span class="font-medium">Attached Photos</span>
		{#if images.length > 0}
			<span class="ml-auto rounded-full bg-neutral-800 px-2 py-0.5 text-caption"
				>{images.length}</span
			>
		{/if}
	</button>

	{#if onRole}<PhotoWarnings {images} roles={photoRoles} remove={removeImage} />{/if}
	{#if expanded}
		<div transition:slide={{ duration: prefersReducedMotion.current ? 0 : 200 }}>
			{#if images.length > 0}
				<!-- Has images: show gallery strip -->
				<div class="mb-3 flex items-center gap-2">
					<ImageIcon class="text-primary-300" size={16} />
					<span class="text-body-sm font-medium text-neutral-200">
						{images.length} photo{images.length !== 1 ? 's' : ''}
					</span>
				</div>

				<!-- Thumbnail gallery -->
				<div class="scrollbar-thin -mx-1 flex gap-2 overflow-x-auto px-1 pb-2">
					{#each images as img, index (`${img.name}-${img.size}-${index}`)}
						<div
							class="group relative shrink-0 overflow-hidden rounded-xl bg-neutral-700 ring-1 ring-neutral-100/10 size-20"
						>
							<img
								src={getThumbnailUrl(img, index)}
								alt="Photo {index + 1}"
								class="object-cover size-full"
							/>
							<button
								type="button"
								class="absolute right-1 top-1 flex items-center justify-center rounded-full bg-neutral-950/70 [@media(hover:hover)]:opacity-0 focus-visible:opacity-100 transition-all hover:bg-error-500 group-hover:opacity-100 size-6"
								aria-label="Remove image"
								onclick={() => removeImage(index)}
							>
								<X class="text-neutral-100" size={14} strokeWidth={2.5} />
							</button>
							<div
								class="absolute bottom-1 left-1 rounded bg-neutral-950/60 px-1.5 py-0.5 text-xxs font-medium text-neutral-100"
							>
								{#if index === selected}
									{#if customThumbnail && cropSource === selected}
										<span class="flex items-center gap-0.5">
											<SquarePen size={10} />
											Edited
										</span>
									{:else}
										Primary
									{/if}
								{:else}
									{index + 1}
								{/if}
							</div>
						</div>
					{/each}
				</div>

				{#if onRole && onCover}
					<div class="space-y-2">
						{#each images as file, i (file)}
							<div
								class="flex flex-wrap items-center gap-2 rounded-lg bg-neutral-800 p-2 text-caption text-neutral-100"
							>
								<img
									src={getThumbnailUrl(file, i)}
									alt={tr('View', 'Снимок') + ' ' + (i + 1)}
									class="size-12 rounded-md object-cover"
								/>
								<select
									class="min-h-touch min-w-0 flex-1 rounded bg-neutral-900 p-1"
									aria-label={tr('Role', 'Роль') + ' ' + (i + 1)}
									value={photoRoles[i] ?? 'other'}
									onchange={(e) => onRole?.(i, e.currentTarget.value as PhotoRole)}
								>
									{#each Object.entries(roles) as [key, labels] (key)}<option value={key}
											>{tr(labels[0], labels[1])}</option
										>{/each}
								</select>
								<button
									type="button"
									aria-label={tr('Cover', 'Обложка') + ' ' + (i + 1)}
									aria-pressed={i === selected}
									class="min-h-touch rounded-lg px-2 text-primary-300 aria-pressed:bg-primary-900"
									onclick={() => onCover?.(i)}
									>{i === selected ? '★' : '☆'} {tr('Cover', 'Обложка')}</button
								>
								{#if i > 0}<button
										type="button"
										class="min-h-touch px-2"
										aria-label={tr('Move up', 'Выше') + ' ' + (i + 1)}
										onclick={() => {
											const copy = [...images];
											copy.splice(i, 1);
											copy.splice(i - 1, 0, file);
											images = copy;
										}}>↑</button
									>{/if}
							</div>
						{/each}
						{#if !photoRoles.includes('overview')}<p class="text-caption text-neutral-300">
								{tr(
									'You can add an overview or mark one above.',
									'Можно добавить общий вид или отметить его выше.'
								)}
							</p>{/if}
						<button
							type="button"
							class="min-h-touch text-caption text-primary-300"
							onclick={() => onCover?.(undefined)}
							>{tr('Use first overview', 'Выбрать первый общий вид')}</button
						>
					</div>
				{/if}
				<div class="flex flex-wrap gap-2">
					{#each images as image, i (image)}
						<button
							type="button"
							class="min-h-touch text-caption text-primary-300 underline"
							onclick={() => downloadOriginal(image)}>Download original {i + 1}</button
						>
					{/each}
				</div>
				<!-- Add more buttons below gallery -->
				<div class="mt-2">
					{@render addPhotoButtons()}
				</div>
			{:else}
				<!-- Empty state: compact add buttons (same style as when photos exist) -->
				<p class="mb-2 text-caption text-neutral-500">
					Add labels, serial numbers, different angles
				</p>
				{@render addPhotoButtons()}
			{/if}
		</div>
	{/if}
</div>
