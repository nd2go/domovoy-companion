<script lang="ts">
	import ItemMatches from '$lib/components/ItemMatches.svelte';
	import PhotoReview from '$lib/components/PhotoReview.svelte';
	import { coverIndex, remapViews } from '$lib/utils/photoRoles';
	import Packing from '$lib/components/Packing.svelte';
	import { onNavigate, goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { onMount, onDestroy, untrack } from 'svelte';
	import { ReviewEditor, copyReviewItem } from '$lib/services/reviewEditor.svelte';
	import { getConfig } from '$lib/api/settings';
	import { showToast } from '$lib/stores/ui.svelte';
	import { scanWorkflow } from '$lib/workflows/scan.svelte';
	import { prepareReviewItem } from '$lib/workflows/prepare-review-item';
	import { createObjectUrlManager } from '$lib/utils/objectUrl';
	import { routeGuards } from '$lib/utils/routeGuard';
	import { getInitPromise } from '$lib/services/bootstrap';
	import type { DeepReadonly, ReviewItem } from '$lib/types';
	import Button from '$lib/components/Button.svelte';
	import StepIndicator from '$lib/components/StepIndicator.svelte';
	import ItemLanguages from '$lib/components/form/ItemLanguages.svelte';
	import { isTranslationKey, translation } from '$lib/utils/itemLanguage';
	import CountFields from '$lib/components/form/CountFields.svelte';
	import { countKeys, countUnits, unitOf } from '$lib/utils/count';
	import ThumbnailEditor from '$lib/components/ThumbnailEditor.svelte';
	import {
		ItemCoreFields,
		ItemExtendedFields,
		ItemCustomFields,
		TagSelector,
		AssetIdInput,
	} from '$lib/components/form';
	import AppContainer from '$lib/components/AppContainer.svelte';
	import ImagesPanel from '$lib/components/ImagesPanel.svelte';
	import AiCorrectionPanel from '$lib/components/AiCorrectionPanel.svelte';
	import BackLink from '$lib/components/BackLink.svelte';
	import ConfirmDialog from '$lib/components/ConfirmDialog.svelte';
	import DuplicateWarningIcon from '$lib/components/DuplicateWarningIcon.svelte';
	import InfoTooltip from '$lib/components/InfoTooltip.svelte';
	import InventoryProperties from '$lib/components/form/InventoryProperties.svelte';
	import { workflowLogger as log } from '$lib/utils/logger';
	import { longpress } from '$lib/actions/longpress';
	import SquarePen from '@lucide/svelte/icons/square-pen';
	import ImageIcon from '@lucide/svelte/icons/image';
	import ChevronsRight from '@lucide/svelte/icons/chevrons-right';
	import Check from '@lucide/svelte/icons/check';

	// Capture limits (loaded from config, with safe defaults)
	let maxImages = $state(30);
	let maxFileSizeMb = $state(10);

	// Get workflow reference
	const workflow = scanWorkflow;

	onNavigate(({ to }) => {
		if (!to || to.url.pathname === resolve('/review')) return;
		return workflow.isEditingFailedItem ? workflow.cancelFailedItemEdit() : workflow.persistAsync();
	});

	// Consume errors where they occur so navigation cannot surface a stale validation failure.
	$effect(() => {
		if (workflow.state.error) {
			showToast(workflow.state.error, 'error');
			workflow.clearError();
		}
	});

	// Object URL manager for cleanup
	const urlManager = createObjectUrlManager();

	// Derived state from workflow
	const detectedItems = $derived(workflow.state.detectedItems);
	const currentIndex = $derived(workflow.state.currentReviewIndex);
	const currentItem = $derived(workflow.currentItem);
	const images = $derived(workflow.state.images);

	// Local UI state
	const editedItem = $derived(workflow.activeReviewDraft);
	let reviewedCard = $state.raw<DeepReadonly<ReviewItem> | null>(null);
	const canReview = $derived(
		!!editedItem?.custom_fields?.source_note?.trim() &&
			countUnits.some(([unit]) => unit === unitOf(editedItem?.custom_fields))
	);

	let showExtendedFields = $state(false);
	let showCustomFields = $state(false);
	let showImagesPanel = $state(false);
	let showAiCorrection = $state(false);
	let showThumbnailEditor = $state(false);
	const editor = new ReviewEditor();
	let isAdvancing = $state(false);
	let checkingMatches = $state(false);
	const isProcessing = $derived(editor.isProcessing || isAdvancing || checkingMatches);
	const allImages = $derived([
		...(editedItem?.originalFile ? [editedItem.originalFile] : []),
		...(editedItem?.additionalImages ?? []),
	]);
	let schemaAvailable = $state(false);
	let propertyEditor = $state<{ validate: () => Promise<boolean> }>();
	let showConfirmAllDialog = $state(false);

	// Track original images to detect modifications (for invalidating compressed URLs)
	let originalImages: readonly File[] = [];

	// Check if item has any extended field data
	function hasExtendedFieldData(item: DeepReadonly<ReviewItem> | null): boolean {
		if (!item) return false;
		return !!(
			item.manufacturer ||
			item.model_number ||
			item.serial_number ||
			item.purchase_price ||
			item.purchase_from ||
			translation(item.custom_fields) ||
			item.notes
		);
	}

	// Check if item has any custom field data
	function hasCustomFieldData(item: DeepReadonly<ReviewItem> | null): boolean {
		if (!item?.custom_fields) return false;
		return Object.keys(item.custom_fields).some(
			(key) =>
				!['source_note', 'reviewed_at'].includes(key) &&
				!countKeys.has(key) &&
				!isTranslationKey(item.custom_fields, key)
		);
	}

	// Identity defines the editor reset boundary, never each autosaved field update.
	$effect(() => {
		const identity = currentItem?.reviewId;
		void identity;
		untrack(() => {
			editor.invalidate();
			if (currentItem) {
				workflow.beginReviewDraft();
				// Build unified images array: original first, then additional
				const imageArray = [
					...(editedItem?.originalFile ? [editedItem.originalFile] : []),
					...(editedItem?.additionalImages || []),
				];
				originalImages = [...imageArray];
				showExtendedFields = hasExtendedFieldData(editedItem);
				showCustomFields = hasCustomFieldData(editedItem);
				showImagesPanel = false;
				showAiCorrection = false;
			}
		});
	});

	// Accordion behavior: when one panel opens, close the others
	function toggleExtendedFields() {
		showExtendedFields = !showExtendedFields;
		if (showExtendedFields) {
			showCustomFields = false;
			showImagesPanel = false;
			showAiCorrection = false;
		}
	}

	function toggleCustomFields() {
		showCustomFields = !showCustomFields;
		if (showCustomFields) {
			showExtendedFields = false;
			showImagesPanel = false;
			showAiCorrection = false;
		}
	}

	function toggleImagesPanel() {
		showImagesPanel = !showImagesPanel;
		if (showImagesPanel) {
			showExtendedFields = false;
			showCustomFields = false;
			showAiCorrection = false;
		}
	}

	function toggleAiCorrection() {
		showAiCorrection = !showAiCorrection;
		if (showAiCorrection) {
			showExtendedFields = false;
			showCustomFields = false;
			showImagesPanel = false;
		}
	}

	// Apply route guard
	onMount(async () => {
		// Wait for auth initialization to complete to avoid race conditions
		// where we check isAuthenticated before initializeAuth clears expired tokens
		await getInitPromise();

		if (!routeGuards.review()) return;

		// Load capture limits from config
		try {
			const config = await getConfig();
			maxImages = config.capture_max_images;
			maxFileSizeMb = config.capture_max_file_size_mb;
		} catch (error) {
			log.warn('Failed to load capture config, using defaults', error);
		}
	});

	// Cleanup on component unmount
	onDestroy(() => {
		editor.invalidate();
		urlManager.cleanup();
	});

	async function goBack() {
		if (workflow.isEditingFailedItem) {
			await workflow.cancelFailedItemEdit();
			goto(resolve('/summary'));
			return;
		}
		await workflow.backToCapture();
		goto(resolve('/capture'));
	}

	async function skipItem() {
		if (isAdvancing) return;
		isAdvancing = true;
		try {
			await workflow.skipItem();
			if (workflow.state.status === 'confirming') await goto(resolve('/summary'));
			else if (workflow.state.status === 'capturing') await goto(resolve('/capture'));

			// Scroll to top for next item
			window.scrollTo({ top: 0, behavior: 'smooth' });
		} finally {
			isAdvancing = false;
		}
	}

	async function confirmItem() {
		if (!editedItem || isAdvancing) return;
		isAdvancing = true;
		try {
			const reviewed = canReview && reviewedCard === editedItem;
			if (propertyEditor && !(await propertyEditor.validate())) return;
			const current = workflow.activeReviewDraft;
			if (!current) return;
			const item = copyReviewItem(current);
			item.reviewed = reviewed;

			await workflow.confirmItem(item);
			if (workflow.state.status === 'confirming') await goto(resolve('/summary'));

			// Scroll to top for next item
			window.scrollTo({ top: 0, behavior: 'smooth' });
		} finally {
			isAdvancing = false;
		}
	}

	function handleLongPressConfirm() {
		if (workflow.isEditingFailedItem) return;
		showConfirmAllDialog = true;
	}

	async function handleConfirmAll() {
		if (isAdvancing || !editedItem) return;
		isAdvancing = true;
		showConfirmAllDialog = false;
		try {
			if (propertyEditor && !(await propertyEditor.validate())) return;
			const current = workflow.activeReviewDraft;
			if (!current) return;
			await workflow.confirmAllRemainingItems(copyReviewItem(current));
			if (workflow.state.status === 'confirming') await goto(resolve('/summary'));
		} finally {
			isAdvancing = false;
		}
	}

	// Calculate remaining items count for dialog
	const remainingCount = $derived(detectedItems.length - currentIndex);

	function toggleTag(tagId: string) {
		if (!editedItem) return;

		const currentTags = editedItem.tag_ids || [];
		if (currentTags.includes(tagId)) {
			workflow.updateReviewDraft({ tag_ids: currentTags.filter((id) => id !== tagId) });
		} else {
			workflow.updateReviewDraft({ tag_ids: [...currentTags, tagId] });
		}
	}

	/** Handle asset ID changes */
	function handleAssetIdChange(value: string | null) {
		if (!editedItem) return;
		workflow.updateReviewDraft({ asset_id: value });
	}

	async function handleAiCorrection(correctionPrompt: string) {
		if (!editedItem) return false;
		const reviewedItemId = currentItem?.reviewId;
		const corrected = await editor.correct(
			editedItem,
			images[editedItem.sourceImageIndex]?.file,
			correctionPrompt,
			() => workflow.currentItem?.reviewId === reviewedItemId,
			(updates) => {
				workflow.updateReviewDraft(updates, reviewedItemId);
			},
			() => editedItem?.tag_ids
		);
		if (corrected) showAiCorrection = false;
		return corrected;
	}

	function setReviewImages(images: File[]) {
		if (editedItem)
			workflow.updateReviewDraft({
				...prepareReviewItem(copyReviewItem(editedItem), images, originalImages),
				...remapViews(copyReviewItem(editedItem), images),
			});
	}

	// Derived images with data URLs for thumbnail editor
	const availableImages = $derived(
		allImages.map((file) => ({
			file,
			dataUrl: urlManager.getUrl(file),
		}))
	);

	// Open thumbnail editor
	function openThumbnailEditor() {
		if (!editedItem) return;
		showThumbnailEditor = true;
	}

	// Handle thumbnail save from editor
	function handleThumbnailSave(
		dataUrl: string,
		sourceImageIndex: number,
		transform: import('$lib/types').ThumbnailTransform
	) {
		if (!editedItem) return;

		workflow.updateReviewDraft({
			customThumbnail: dataUrl,
			thumbnailTransform: { ...transform, sourceImageIndex },
		});

		showThumbnailEditor = false;
	}

	// A crop changes only the preview of its source.
	const displayThumbnail = $derived.by(() => {
		if (!editedItem) return null;
		const index = coverIndex(editedItem);
		if (editedItem.customThumbnail) return editedItem.customThumbnail;
		if (allImages[index]) return urlManager.getUrl(allImages[index]);
		return null;
	});

	// Sync object URLs when images change (cleanup removed files only)
	$effect(() => {
		urlManager.sync(allImages);
	});
</script>

<svelte:head>
	<title>Review Items - Homebox Companion</title>
</svelte:head>

<div class="animate-in pb-32">
	<StepIndicator currentStep={3} />
	{#if workflow.packingSession}<Packing />{/if}

	<h2 class="mb-1 text-h2 text-neutral-100">Review Items</h2>
	<p class="mb-6 text-body-sm text-neutral-400">Edit or skip detected items</p>
	{#if !workflow.isEditingFailedItem}
		<p class="mb-4 text-caption text-neutral-400" role="status" aria-live="polite">
			{workflow.saveState === 'saving'
				? 'Saving…'
				: workflow.saveState === 'saved'
					? 'Saved'
					: 'Unable to save. Keep this page open and retry.'}
		</p>
		{#if workflow.saveState === 'error'}
			<Button variant="secondary" onclick={() => workflow.persistAsync()}>Retry save</Button>
		{/if}
	{/if}

	<BackLink
		href={workflow.isEditingFailedItem ? '/summary' : '/capture'}
		label={workflow.isEditingFailedItem ? 'Back to Summary' : 'Back to Capture'}
		onclick={goBack}
		disabled={isProcessing}
	/>

	{#if editedItem}
		{@const thumbnail = displayThumbnail}

		<div
			class="mb-4 overflow-hidden rounded-2xl border border-neutral-700 bg-neutral-900 shadow-md"
		>
			<!-- Thumbnail section -->
			{#if thumbnail}
				<div class="group relative aspect-video bg-neutral-800">
					<img src={thumbnail} alt={editedItem.name} class="object-contain size-full" />
					<!-- Edit overlay - always visible on mobile, hover on desktop -->
					<button
						type="button"
						class="absolute bottom-3 right-3 flex min-h-touch items-center gap-2 rounded-lg bg-neutral-950/70 px-3 py-2.5 text-body-sm text-neutral-100 transition-all hover:bg-neutral-950/90 focus:outline-hidden focus:ring-2 focus:ring-neutral-100/50 md:[@media(hover:hover)]:opacity-0 md:group-hover:opacity-100 focus-visible:opacity-100"
						onclick={openThumbnailEditor}
						aria-label="Edit thumbnail image"
					>
						<SquarePen size={16} strokeWidth={1.5} />
						<span>Edit Thumbnail</span>
					</button>
					{#if editedItem.customThumbnail}
						<span
							class="absolute left-3 top-3 rounded bg-primary-600/90 px-2 py-1 text-caption font-medium text-neutral-100"
						>
							Edited preview · {(editedItem.thumbnailTransform?.sourceImageIndex ?? 0) + 1}
						</span>
					{/if}
				</div>
			{:else}
				<!-- No image placeholder -->
				<div
					class="flex aspect-video flex-col items-center justify-center bg-neutral-800 text-neutral-500"
				>
					<ImageIcon class="mb-2 opacity-40" size={64} strokeWidth={1} />
					<p class="text-body-sm">No image available</p>
					<p class="mt-1 text-caption">Add photos below</p>
				</div>
			{/if}

			<!-- Duplicate warning banner -->
			{#if editedItem.duplicate_match}
				<div
					class="mx-4 mt-4 flex items-center gap-3 rounded-lg border border-warning-500/30 bg-warning-500/10 p-3"
				>
					<DuplicateWarningIcon match={editedItem.duplicate_match} />
					<div class="text-body-sm">
						<p class="font-medium text-warning-300">Possible Duplicate</p>
						<p class="text-warning-200/80">This item may already exist in your inventory</p>
						<p class="mt-0.5 text-caption text-warning-200/60">
							Serial number "{editedItem.duplicate_match.serial_number}" found in "{editedItem
								.duplicate_match.item_name}"
						</p>
					</div>
				</div>
			{/if}

			<fieldset class="min-w-0 space-y-5 p-4" disabled={isProcessing}>
				<!-- Core fields: name, quantity, description -->
				<ItemCoreFields
					bind:name={() => editedItem!.name, (name) => workflow.updateReviewDraft({ name })}
					bind:quantity={
						() => editedItem!.quantity, (quantity) => workflow.updateReviewDraft({ quantity })
					}
					bind:description={
						() => editedItem!.description,
						(description) => workflow.updateReviewDraft({ description })
					}
					idPrefix="review"
				/>

				<CountFields
					fields={editedItem.custom_fields}
					quantity={editedItem.quantity}
					onChange={(custom_fields) => workflow.updateReviewDraft({ custom_fields })}
				/>

				<label class="block text-body-sm">
					Source
					<input
						class="input mt-1 w-full"
						maxlength="500"
						placeholder="Photo, label or manual count"
						value={editedItem.custom_fields?.source_note ?? ''}
						oninput={(event) =>
							workflow.updateReviewDraft({
								custom_fields: {
									...editedItem?.custom_fields,
									source_note: event.currentTarget.value,
								},
							})}
					/>
				</label>
				<!-- Asset ID field -->
				<AssetIdInput
					identity={currentItem}
					value={editedItem.asset_id ?? null}
					onChange={handleAssetIdChange}
				/>

				{#if !workflow.isEditingFailedItem}
					{#key editedItem}<ItemMatches
							item={editedItem}
							skip={skipItem}
							confirmNew={confirmItem}
							bind:busy={checkingMatches}
						/>{/key}
				{/if}
				<!-- Tags with chip selection -->
				<TagSelector selectedIds={[...(editedItem.tag_ids ?? [])]} onToggle={toggleTag} />

				<!-- Extended fields panel -->
				<ItemExtendedFields
					bind:manufacturer={
						() => editedItem!.manufacturer,
						(manufacturer) => workflow.updateReviewDraft({ manufacturer })
					}
					bind:modelNumber={
						() => editedItem!.model_number,
						(model_number) => workflow.updateReviewDraft({ model_number })
					}
					bind:serialNumber={
						() => editedItem!.serial_number,
						(serial_number) => workflow.updateReviewDraft({ serial_number })
					}
					bind:purchasePrice={
						() => editedItem!.purchase_price,
						(purchase_price) => workflow.updateReviewDraft({ purchase_price })
					}
					bind:purchaseFrom={
						() => editedItem!.purchase_from,
						(purchase_from) => workflow.updateReviewDraft({ purchase_from })
					}
					bind:notes={() => editedItem!.notes, (notes) => workflow.updateReviewDraft({ notes })}
					expanded={showExtendedFields}
					onToggle={toggleExtendedFields}
					idPrefix="review"
				>
					{#key editedItem.reviewId}
						<ItemLanguages
							fields={editedItem.custom_fields}
							onChange={(custom_fields) => workflow.updateReviewDraft({ custom_fields })}
						/>
					{/key}
				</ItemExtendedFields>

				<InventoryProperties
					item={editedItem}
					onUpdate={(updates, id) => workflow.updateReviewDraft(updates, id)}
					bind:available={schemaAvailable}
					bind:this={propertyEditor}
					disabled={isProcessing}
				/>

				<fieldset class="space-y-2 rounded-xl border border-neutral-700 p-3 text-body-sm">
					<label class="flex items-start gap-3"
						><input
							type="checkbox"
							class="mt-1 size-4"
							checked={canReview && reviewedCard === editedItem}
							disabled={!canReview || isProcessing}
							onchange={(event) => (reviewedCard = event.currentTarget.checked ? editedItem : null)}
						/>I checked the entire card</label
					>
					<p class="text-neutral-400">
						{canReview
							? 'Confirm this item to record the review time. Any edit clears the check.'
							: 'Select a count unit and enter the source to mark the card as reviewed.'}
					</p>
				</fieldset>
				<!-- Custom fields panel (only when custom fields are configured) -->
				{#if !schemaAvailable && editedItem.custom_fields && Object.keys(editedItem.custom_fields).length > 0}
					<ItemCustomFields
						bind:customFields={
							() => editedItem!.custom_fields!,
							(custom_fields) => workflow.updateReviewDraft({ custom_fields })
						}
						expanded={showCustomFields}
						onToggle={toggleCustomFields}
						idPrefix="review"
					/>
				{/if}

				<!-- Images panel -->
				<ImagesPanel
					bind:images={() => allImages, setReviewImages}
					customThumbnail={editedItem.customThumbnail}
					cropSource={editedItem.thumbnailTransform?.sourceImageIndex ?? 0}
					selected={coverIndex(editedItem)}
					photoRoles={editedItem.photoRoles}
					onRole={(index, role) =>
						workflow.updateReviewDraft({
							photoRoles: allImages.map((_, i) =>
								i === index ? role : (editedItem?.photoRoles?.[i] ?? 'other')
							),
						})}
					onCover={(manualCover) => workflow.updateReviewDraft({ manualCover })}
					onCustomThumbnailClear={() => {
						if (editedItem) {
							workflow.updateReviewDraft({ customThumbnail: undefined });
						}
					}}
					expanded={showImagesPanel}
					onToggle={toggleImagesPanel}
					{maxFileSizeMb}
					{maxImages}
				/>

				{#key editedItem.reviewId}
					<PhotoReview
						item={editedItem}
						{editor}
						images={allImages}
						update={(values) => workflow.updateReviewDraft(values)}
					/>
				{/key}

				<!-- AI Correction panel -->
				<AiCorrectionPanel
					expanded={showAiCorrection}
					loading={isProcessing}
					onToggle={toggleAiCorrection}
					onCorrect={handleAiCorrection}
				/>
			</fieldset>
		</div>
	{:else}
		<div class="py-12 text-center text-neutral-500">
			<p>No items to review</p>
		</div>
	{/if}

	{#if showThumbnailEditor && editedItem && allImages.length > 0}
		<ThumbnailEditor
			images={availableImages}
			itemName={editedItem.name}
			initialTransform={editedItem.thumbnailTransform}
			onSave={handleThumbnailSave}
			onClose={() => (showThumbnailEditor = false)}
		/>
	{/if}
</div>

<!-- Sticky action footer -->
{#if editedItem}
	<div
		class="bottom-nav-offset fixed z-40 border-t border-neutral-700 bg-neutral-900/95 backdrop-blur-lg inset-x-0"
	>
		<AppContainer>
			<!-- Item counter in footer for mobile - positioned above bottom nav -->
			<div class="flex items-center justify-center py-3 md:hidden">
				<span class="text-body-sm font-medium text-neutral-300">
					Item {currentIndex + 1} of {detectedItems.length}
				</span>
			</div>
			<!-- Action buttons -->
			<div class="flex gap-3 px-4 pb-4">
				{#if !workflow.isEditingFailedItem}
					<div class="flex-1">
						<Button variant="secondary" full onclick={skipItem} disabled={isProcessing}>
							<ChevronsRight size={20} strokeWidth={1.5} />
							<span>Skip</span>
						</Button>
					</div>
				{/if}
				<div
					class="flex flex-1 items-center gap-1"
					use:longpress={{
						onLongPress: handleLongPressConfirm,
						disabled: isProcessing || workflow.isEditingFailedItem,
					}}
				>
					<Button variant="primary" full onclick={confirmItem} disabled={isProcessing}>
						<Check size={20} strokeWidth={2} />
						<span>{workflow.isEditingFailedItem ? 'Save Changes' : 'Confirm'}</span>
					</Button>
					{#if !workflow.isEditingFailedItem}
						<InfoTooltip text="Long-press to confirm all remaining items at once." />
					{/if}
				</div>
			</div>
		</AppContainer>
	</div>
{/if}

<!-- Confirm All Dialog -->
<ConfirmDialog
	open={showConfirmAllDialog}
	title="Confirm All Remaining Items"
	message="Confirm all {remainingCount} remaining {remainingCount === 1
		? 'item'
		: 'items'} and proceed to review & submit?"
	confirmLabel="Confirm All"
	cancelLabel="Cancel"
	onConfirm={handleConfirmAll}
	onCancel={() => (showConfirmAllDialog = false)}
/>
