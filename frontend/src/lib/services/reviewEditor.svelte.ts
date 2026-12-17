import { textKeys } from '$lib/utils/itemLanguage';
import { vision } from '$lib/api/vision';
import { authStore } from '$lib/stores/auth.svelte';
import { tagStore } from '$lib/stores/tags.svelte';
import { showToast } from '$lib/stores/ui.svelte';
import { workflowLogger as log } from '$lib/utils/logger';
import type { DeepReadonly, ReviewItem } from '$lib/types';

/** Make an independent form draft while preserving File identity for upload/cache checks. */
export function copyReviewItem(item: DeepReadonly<ReviewItem>): ReviewItem {
	return {
		...item,
		inventory_suggestion: item.inventory_suggestion
			? {
					...item.inventory_suggestion,
					properties: item.inventory_suggestion.properties.map((row) => ({ ...row })),
				}
			: item.inventory_suggestion,
		inputUnits: item.inputUnits ? { ...item.inputUnits } : undefined,
		tag_ids: item.tag_ids ? [...item.tag_ids] : item.tag_ids,
		additionalImages: item.additionalImages ? [...item.additionalImages] : undefined,
		compressedAdditionalDataUrls: item.compressedAdditionalDataUrls
			? [...item.compressedAdditionalDataUrls]
			: undefined,
		thumbnailTransform: item.thumbnailTransform ? { ...item.thumbnailTransform } : undefined,
		custom_fields: item.custom_fields ? { ...item.custom_fields } : item.custom_fields,
		duplicate_match: item.duplicate_match ? { ...item.duplicate_match } : item.duplicate_match,
	};
}

/** Page-scoped correction requests; discarded responses cannot affect another review or account. */
export class ReviewEditor {
	private request: AbortController | null = null;
	private _isProcessing = $state(false);

	get isProcessing(): boolean {
		return this._isProcessing;
	}

	invalidate(): void {
		this.request?.abort();
		this.request = null;
		this._isProcessing = false;
	}

	async correct(
		item: DeepReadonly<ReviewItem>,
		image: File | undefined,
		prompt: string,
		isCurrent: () => boolean,
		apply: (updates: Partial<ReviewItem>) => void,
		currentTagIds: () => readonly string[] | null | undefined = () => item.tag_ids,
		{ detailOnly = false }: { detailOnly?: boolean } = {}
	): Promise<boolean> {
		if (this._isProcessing) return false;
		if (!image) {
			showToast('Original image not found', 'error');
			return false;
		}
		const request = new AbortController();
		const scope = authStore.verifiedScope;
		const connection = authStore.connection;
		const valid = () =>
			this.request === request &&
			!request.signal.aborted &&
			isCurrent() &&
			authStore.connection === connection &&
			authStore.verifiedScope?.contextId === scope?.contextId &&
			authStore.verifiedScope?.groupId === scope?.groupId;
		this.request = request;
		this._isProcessing = true;
		try {
			const response = await vision.correct(
				image,
				{
					name: item.name,
					quantity: item.quantity,
					description: item.description,
					manufacturer: item.manufacturer,
					model_number: item.model_number,
					serial_number: item.serial_number,
					purchase_price: item.purchase_price,
					purchase_from: item.purchase_from,
					notes: item.notes,
				},
				prompt,
				{ signal: request.signal, detailOnly }
			);
			if (!valid() || !response.items.length) return false;
			const corrected = response.items[0];
			// Suggestions may add tags, but correction never removes an explicit selection.
			// Only collection-verified metadata can authorize new suggested IDs.
			try {
				await tagStore.fetchTags();
			} catch {
				// Keep the draft intact when metadata is unavailable.
			}
			if (!valid()) return false;
			const suggestions = tagStore.fetched ? tagStore.validateIds(corrected.tag_ids) : [];
			// eslint-disable-next-line svelte/prefer-svelte-reactivity -- One-shot normalization, not reactive state
			const tagIds = [...new Set([...(currentTagIds() ?? []), ...suggestions])];
			apply({
				name: corrected.name,
				inventory_suggestion: corrected.inventory_suggestion ?? null,
				quantity: corrected.quantity,
				description: corrected.description ?? item.description,
				tag_ids: tagIds,
				manufacturer: corrected.manufacturer ?? item.manufacturer,
				model_number: corrected.model_number ?? item.model_number,
				serial_number: corrected.serial_number ?? item.serial_number,
				purchase_price: corrected.purchase_price ?? item.purchase_price,
				purchase_from: corrected.purchase_from ?? item.purchase_from,
				notes: corrected.notes ?? item.notes,
				...(corrected.custom_fields != null
					? {
							custom_fields: {
								...item.custom_fields,
								...Object.fromEntries(
									Object.entries(corrected.custom_fields).filter(
										([key]) =>
											key.trim().toLowerCase() !== 'reviewed_at' &&
											!textKeys.has(key.trim().toLowerCase())
									)
								),
							},
						}
					: {}),
			});
			return true;
		} catch (error) {
			if (valid()) {
				log.error('AI correction failed:', error);
				showToast(error instanceof Error ? error.message : 'Correction failed', 'error');
			}
			return false;
		} finally {
			if (this.request === request) {
				this.request = null;
				this._isProcessing = false;
			}
		}
	}
}
