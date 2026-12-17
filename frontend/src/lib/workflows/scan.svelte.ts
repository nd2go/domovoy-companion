import { createUuidV4 } from '$lib/utils/uuid';
import { visionSession } from '$lib/services/visionSession';
/**
 * ScanWorkflow - Coordinates the entire scan-to-submit workflow
 *
 * This class acts as a facade/coordinator that:
 * - Manages overall workflow status and transitions
 * - Manages location state
 * - Delegates to specialized services for each phase
 * - Maintains backward compatibility for existing page components
 *
 * Services:
 * - CaptureService: Image management
 * - AnalysisService: AI detection
 * - ReviewService: Item review and confirmation
 * - SubmissionService: Homebox submission
 */

import { itemValidationError } from '$lib/utils/itemValidation';
import { workflowLogger as log } from '$lib/utils/logger';
import { CaptureService } from './capture.svelte';
import { AnalysisService } from './analysis.svelte';
import { ReviewService } from './review.svelte';
import { SubmissionService } from './submission.svelte';
import type {
	ScanStateView,
	DeepReadonly,
	ScanStatus,
	CapturedImage,
	ReviewItem,
	ConfirmedItem,
	SubmissionResult,
	ImageAnalysisStatus,
} from '$lib/types';
import {
	type StoredSession,
	serializeImage,
	serializeReviewItem,
	serializeConfirmedItem,
	deserializeImage,
	deserializeReviewItem,
	deserializeConfirmedItem,
	dataUrlToFile,
	fileToDataUrl,
} from '$lib/services/serialize';
import * as sessionPersistence from '$lib/services/sessionPersistence';
import { ApiError } from '$lib/api/client';
import {
	confirmation,
	confirmationData,
	saves,
	type Confirmation,
	type Receipt,
} from '$lib/api/confirmation';
import { originalPhoto, restorePreview } from '$lib/utils/validateCaptureImage';
import { drafts, type ServerDraft } from '$lib/api/drafts';
import { captureSessionScope } from '$lib/services/sessionPersistence';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Debounce delay for auto-persist in milliseconds */
const AUTO_PERSIST_DEBOUNCE_MS = 1000;

// =============================================================================
// SCAN WORKFLOW CLASS
// =============================================================================

class ScanWorkflow {
	// =========================================================================
	// SERVICES
	// =========================================================================

	private captureService = new CaptureService();
	private analysisService = new AnalysisService();
	private reviewService = new ReviewService();
	private submissionService = new SubmissionService();
	private _persistedCreatedAt: number | null = null;
	private _persistedSessionId: string | null = null;
	private persistQueue: Promise<void> = Promise.resolve();

	// =========================================================================
	// WORKFLOW STATE
	// =========================================================================

	/** Current workflow status */
	private _status = $state<ScanStatus>('idle');

	/** Selected location ID */
	private _locationId = $state<string | null>(null);

	/** Selected location name */
	private _locationName = $state<string | null>(null);

	/** Selected location path */
	private _locationPath = $state<string | null>(null);

	/** Selected parent item ID (for sub-item relationships) */
	packingSession = $state<string | undefined>();
	private _parentItemId = $state<string | null>(null);

	/** Selected parent item name */
	private _parentItemName = $state<string | null>(null);

	/** Current error message */
	private _error = $state<string | null>(null);

	/** Debounce timer for auto-persist */
	private _persistTimeout: ReturnType<typeof setTimeout> | null = null;

	/** Flag to skip the initial effect run (avoids persist on construction) */
	private _isFirstEffectRun = true;
	private contextGeneration = 0;

	private latestDraft = $state.raw<ServerDraft | null>(null);
	pending = $state.raw<Confirmation | null>(null);
	receipt = $state.raw<Receipt | null>(null);
	resumingAnalysis = $state(false);

	get useJournal(): boolean {
		if (this.pending) return true;
		// Finish submissions from older clients with their original checkpoints.
		return (
			this.latestDraft?.recovery_version === 1 &&
			!Object.keys(this.submissionService.itemStatuses).length
		);
	}

	async submitConfirmed(decision?: {
		index: number;
		choice: Record<string, unknown>;
		photo?: string;
	}): Promise<boolean> {
		const generation = this.contextGeneration;
		if (!captureSessionScope())
			throw new Error('Verify the Homebox account and collection before saving.');
		if (!this.pending) {
			if (this.reviewService.confirmedItems.some((item) => itemValidationError(item)))
				throw new Error('Fix the invalid item fields before submitting.');
			await this.persistAsync();
			if (generation !== this.contextGeneration) return false;
			if (!this.latestDraft || !this.useJournal)
				throw new Error('Reopen the saved draft to continue.');
			this.pending = confirmation(this.latestDraft);
		}
		const id = visionSession.draftId;
		const body = this.pending;
		let result: Receipt;
		try {
			if (this.receipt?.complete) {
				result = this.receipt;
			} else if (decision) {
				const { index, choice, photo } = decision;
				result = await saves.resolve(
					id,
					index,
					{ ...choice, operation_id: body.operation_id, revision: body.revision },
					photo
				);
			} else {
				result = await saves.submit(id, body);
			}
		} catch (error) {
			if (generation !== this.contextGeneration) return false;
			if (!this.receipt && error instanceof ApiError && [413, 422].includes(error.status)) {
				const remote = await drafts.read(id);
				if (generation === this.contextGeneration && !remote.confirmed) this.pending = null;
			}
			throw error;
		}
		if (generation !== this.contextGeneration) return false;
		if (!result.rows)
			throw new Error('The server is checking the save. Continue in a few seconds.');
		if (
			result.operation_id !== body.operation_id ||
			result.revision !== body.revision ||
			result.rows.length !== body.items.length
		)
			throw new Error('The save changed. Reopen this draft.');
		this.receipt = result;
		if (!result.complete) return false;
		const snapshot = this.submissionService.snapshot();
		result.rows.forEach((row, index) => {
			if (!row.entity_id || row.status !== 'saved')
				throw new Error('Check the saved item before continuing.');
			snapshot.itemStatuses[index] = 'success';
			snapshot.createdItemIds[index] = row.entity_id;
		});
		this.submissionService.restore(snapshot);
		this.submissionService.saveResult(
			this.reviewService.confirmedItems,
			this._locationName,
			this._locationId
		);
		this._status = 'complete';
		await this.completeDraft();
		return generation === this.contextGeneration;
	}

	private acceptedPhotoIds = new Set<string>();
	private photoIds = new WeakMap<File, string>();
	private serverWrite: Promise<void> = Promise.resolve();
	private serverRecovery: ServerDraft | null = null;
	private serverRecoveries: ServerDraft[] = [];
	private legacyRecovery: StoredSession | null = null;
	/** Changes synchronously whenever an analysis is started or invalidated. */
	private _analysisAttemptId = 0;
	private retryStartStatuses: Record<number, ImageAnalysisStatus> | null = null;

	/** Confirmed-item index currently being edited after a failed submission. */
	private failedItemEditIndex = $state<number | null>(null);
	private _saveState = $state<'saving' | 'saved' | 'error'>('saved');
	private saveRevision = 0;
	private persistAttempt = 0;

	get saveState(): 'saving' | 'saved' | 'error' {
		return this._saveState;
	}

	// =========================================================================
	// CONSTRUCTOR (auto-persist setup)
	// =========================================================================

	constructor() {
		if (typeof window !== 'undefined') {
			this.setupAutoPersist();
		}
	}

	/**
	 * Setup automatic persistence using Svelte 5 effects.
	 * State changes are debounced (1s) and persisted to IndexedDB.
	 */
	private setupAutoPersist(): void {
		// Use $effect.root to create effect outside component lifecycle
		// Note: For a singleton, we don't need to store/call the cleanup function
		$effect.root(() => {
			$effect(() => {
				// == Dependency tracking ==
				// Must explicitly read all state we want to track
				const status = this._status;
				const locationId = this._locationId;
				const locationName = this._locationName;
				const locationPath = this._locationPath;
				const parentItemId = this._parentItemId;
				const parentItemName = this._parentItemName;
				const images = this.captureService.images;
				const detectedItems = this.reviewService.detectedItems;
				const confirmedItems = this.reviewService.confirmedItems;
				const currentReviewIndex = this.reviewService.currentReviewIndex;
				const imageStatuses = this.analysisService.imageStatuses;
				const isEditingFailedItem = this.failedItemEditIndex !== null;

				// DEPENDENCY TRACKING:
				// Svelte 5's $effect tracks reads automatically. The void statements below
				// ensure we re-run when these values change, even though we don't use
				// them directly in this effect body. This is necessary because:
				// 1. Array lengths - Svelte tracks array references, not lengths
				// 2. Location/parent names - we persist them but don't act on them here
				// 3. Scalar values need void to satisfy ESLint unused-vars rule
				void images.length;
				void detectedItems.length;
				void confirmedItems.length;
				void Object.keys(imageStatuses).length;
				void locationId;
				void locationName;
				void locationPath;
				void parentItemName;
				void parentItemId;
				void currentReviewIndex;
				void isEditingFailedItem;

				// Skip the very first effect run (avoids persisting on construction)
				if (this._isFirstEffectRun) {
					this._isFirstEffectRun = false;
					return;
				}

				// Don't persist terminal/transient states
				if (
					isEditingFailedItem ||
					this.pending ||
					this.resumingAnalysis ||
					status === 'idle' ||
					status === 'complete' ||
					status === 'analyzing' ||
					status === 'submitting'
				) {
					return;
				}

				// Schedule debounced persist
				this.schedulePersist();
			});
			const flush = () => this.flushPendingPersist();
			window.addEventListener('beforeunload', flush);
			window.addEventListener('pagehide', flush);
			return () => {
				window.removeEventListener('beforeunload', flush);
				window.removeEventListener('pagehide', flush);
				if (this._persistTimeout) clearTimeout(this._persistTimeout);
			};
		});

		// Flush pending persist on tab close.
		// NOTE: beforeunload has very limited time for async operations.
		// Modern browsers may not wait for IndexedDB writes to complete.
		// This is a best-effort attempt - critical persists should use persistAsync().
	}

	/** Schedule a debounced persist (1 second delay) */
	private schedulePersist(): void {
		this._saveState = 'saving';
		this.saveRevision++;
		if (this._persistTimeout) {
			clearTimeout(this._persistTimeout);
		}
		this._persistTimeout = setTimeout(() => {
			this._persistTimeout = null;
			void this._doPersist();
		}, AUTO_PERSIST_DEBOUNCE_MS);
	}

	/**
	 * Flush any pending persist immediately (best-effort for beforeunload).
	 *
	 * IMPORTANT: This triggers an async persist but does NOT await it.
	 * Browser may not complete IndexedDB writes during beforeunload.
	 * For guaranteed persistence, call persistAsync() at critical points
	 * (e.g., after analysis completes, before navigation).
	 */
	private flushPendingPersist(): void {
		if (this.failedItemEditIndex !== null) return;

		if (this._persistTimeout) {
			clearTimeout(this._persistTimeout);
			this._persistTimeout = null;
			// Fire-and-forget: browser may not wait for this to complete
			void this._doPersist();
		}
	}

	/** Stable state view; mutations go through workflow methods. */
	private _stateView: ScanStateView | null = null;

	get state(): ScanStateView {
		if (!this._stateView) {
			// eslint-disable-next-line @typescript-eslint/no-this-alias -- Getters read live workflow state
			const workflow = this;
			this._stateView = Object.freeze({
				get status() {
					return workflow._status;
				},
				get locationId() {
					return workflow._locationId;
				},
				get locationName() {
					return workflow._locationName;
				},
				get locationPath() {
					return workflow._locationPath;
				},
				get parentItemId() {
					return workflow._parentItemId;
				},
				get parentItemName() {
					return workflow._parentItemName;
				},
				get images() {
					return workflow.captureService.images;
				},
				get analysisProgress() {
					return workflow.analysisService.progress;
				},
				get imageStatuses() {
					return workflow.analysisService.imageStatuses;
				},
				get detectedItems() {
					return workflow.reviewService.detectedItems;
				},
				get currentReviewIndex() {
					return workflow.reviewService.currentReviewIndex;
				},
				get confirmedItems() {
					return workflow.reviewService.confirmedItems;
				},
				get submissionProgress() {
					return workflow.submissionService.progress;
				},
				get itemStatuses() {
					return workflow.submissionService.itemStatuses;
				},
				get lastSubmissionResult() {
					return workflow.submissionService.lastResult;
				},
				get submissionErrors() {
					return workflow.submissionService.lastErrors;
				},
				get error() {
					return workflow._error;
				},
			});
		}
		return this._stateView;
	}

	// =========================================================================
	// LOCATION ACTIONS
	// =========================================================================

	/** Set the selected location (clears parent item since items are location-specific) */
	setLocation(id: string, name: string, path: string): void {
		// If changing to a different location, clear parent item
		if (this._locationId !== id) {
			this.packingSession = undefined;
			this._parentItemId = null;
			this._parentItemName = null;
		}
		this._locationId = id;
		this._locationName = name;
		this._locationPath = path;
		this._status = 'capturing';
		this._error = null;
	}

	/** Clear location selection (also clears parent item since it's location-specific) */
	clearLocation(): void {
		this.packingSession = undefined;
		this._locationId = null;
		this._locationName = null;
		this._locationPath = null;
		this._parentItemId = null;
		this._parentItemName = null;
		this._status = 'location';
	}

	/** Set the parent item (for sub-item relationships) */
	setParentItem(id: string, name: string, session?: string): void {
		this.packingSession = session;
		this._parentItemId = id;
		this._parentItemName = name;
	}

	/** Clear parent item selection */
	clearParentItem(): void {
		this.packingSession = undefined;
		this._parentItemId = null;
		this._parentItemName = null;
	}

	// =========================================================================
	// IMAGE CAPTURE ACTIONS (delegated to CaptureService)
	// =========================================================================

	private changeAnalysisInput(): void {
		if (!this.resumingAnalysis) return;
		this.resumingAnalysis = false;
		visionSession.discardJobs();
	}

	/** Add a captured image */
	addImage(image: CapturedImage): void {
		this.changeAnalysisInput();
		this.captureService.addImage(image);
	}

	/** Remove an image by index */
	removeImage(index: number): void {
		this.changeAnalysisInput();
		this.captureService.removeImage(index);
	}

	/** Update image options (separateItems, extraInstructions, assetId) */
	updateImageOptions(
		index: number,
		options: Partial<Pick<CapturedImage, 'separateItems' | 'extraInstructions' | 'assetId'>>
	): void {
		this.changeAnalysisInput();
		this.captureService.updateImageOptions(index, options);
	}

	/** Add additional images to a captured image */
	addAdditionalImages(imageIndex: number, files: File[], dataUrls: string[]): void {
		this.changeAnalysisInput();
		this.captureService.addAdditionalImages(imageIndex, files, dataUrls);
	}

	/** Remove an additional image */
	removeAdditionalImage(imageIndex: number, additionalIndex: number): void {
		this.changeAnalysisInput();
		this.captureService.removeAdditionalImage(imageIndex, additionalIndex);
	}

	/** Clear all captured images */
	clearImages(): void {
		this.changeAnalysisInput();
		this.captureService.clear();
	}

	private async retainOriginals(): Promise<void> {
		const generation = this.contextGeneration;
		const draftId = visionSession.draftId;
		const remote = await drafts.create(draftId, this.packingSession);
		if (generation !== this.contextGeneration)
			throw new Error('The collection changed during photo upload');
		if (visionSession.serverRevision === null) visionSession.serverRevision = remote.revision;
		for (const image of this.captureService.images) {
			image.id ??= createUuidV4();
			if (!this.acceptedPhotoIds.has(image.id)) {
				await drafts.upload(draftId, image.id, image.file);
				this.acceptedPhotoIds.add(image.id);
			}
			image.additionalIds ??= image.additionalFiles?.map(() => createUuidV4()) ?? [];
			for (const [index, file] of (image.additionalFiles ?? []).entries()) {
				const id = image.additionalIds[index];
				if (!id) throw new Error('Photo ID is missing');
				if (!this.acceptedPhotoIds.has(id)) {
					await drafts.upload(draftId, id, file);
					this.acceptedPhotoIds.add(id);
				}
			}
			if (generation !== this.contextGeneration)
				throw new Error('The collection changed during photo upload');
		}
	}

	// =========================================================================
	// ANALYSIS (delegated to AnalysisService)
	// =========================================================================

	/** Start image analysis - coordinates with AnalysisService */
	async startAnalysis(onSaved?: () => void): Promise<void> {
		log.info('ScanWorkflow.startAnalysis() called');

		// Prevent starting a new analysis if one is already in progress
		if (this._status === 'analyzing') {
			log.warn('Analysis already in progress (status check), ignoring duplicate request');
			this._error = 'Analysis already in progress';
			return;
		}

		if (!this.captureService.hasImages) {
			log.warn('No images to analyze, returning early');
			this._error = 'Please add at least one image';
			return;
		}

		const attemptId = ++this._analysisAttemptId;
		const generation = this.contextGeneration;
		this.retryStartStatuses = null;
		this._status = 'analyzing';
		this._error = null;
		const current = () =>
			generation === this.contextGeneration && attemptId === this._analysisAttemptId;
		try {
			await this.retainOriginals();
			if (!current()) return;
			await this.persistAsync();
			if (!current()) return;
			onSaved?.();
			if (this.resumingAnalysis) {
				await visionSession.waitForJobs();
				if (!current()) return;
			}
		} catch (error) {
			if (current()) {
				this._status = 'capturing';
				this.resumingAnalysis = visionSession.hasJobs;
				this._error = error instanceof Error ? error.message : 'Could not save original photos';
			}
			return;
		}

		this.resumingAnalysis = false;
		const result = await this.analysisService.analyze(this.captureService.images);
		if (generation !== this.contextGeneration) return;

		// Check if cancelled (status may have changed)
		if (
			attemptId !== this._analysisAttemptId ||
			generation !== this.contextGeneration ||
			this._status !== 'analyzing' ||
			result.cancelled
		) {
			log.debug('Analysis was cancelled or status changed during processing');
			return;
		}

		if (result.success) {
			this.reviewService.setDetectedItems(result.items);

			// Check if there were partial failures
			if (result.failedCount > 0) {
				if (result.error) this._error = result.error;
				this._status = 'partial_analysis';
				log.warn(
					`Analysis complete with partial failures: ${result.items.length} items detected, ${result.failedCount} image(s) failed`
				);
			} else {
				this._status = 'reviewing';
				log.info(
					`Analysis complete! Detected ${result.items.length} item(s), transitioning to review`
				);
			}
		} else {
			this._error = result.error || 'Analysis failed';
			this._status = 'capturing';
			log.error(`Analysis failed: ${this._error}, returning to capture mode`);
		}

		// Persist after analysis completes (success or partial)
		// IMPORTANT: Await persist to ensure data is saved before user can close tab
		if (this._status !== 'capturing') {
			await this.persistAsync();
		}
	}

	/** Retry analysis for failed images only */
	async retryFailedAnalysis(): Promise<void> {
		log.info('ScanWorkflow.retryFailedAnalysis() called');

		if (this._status !== 'partial_analysis') {
			log.warn('Not in partial_analysis state, ignoring retry request');
			return;
		}

		if (!this.analysisService.hasFailedImages()) {
			log.warn('No failed images to retry');
			await this.continueWithSuccessful();
			return;
		}

		log.info(`Retrying ${this.analysisService.failedCount} failed image(s)`);
		const attemptId = ++this._analysisAttemptId;
		const generation = this.contextGeneration;
		this.retryStartStatuses = { ...this.analysisService.imageStatuses };

		// Set status to analyzing
		this._status = 'analyzing';
		this._error = null;

		// Get existing items
		const existingItems = this.reviewService.detectedItems;

		// Retry failed images
		const result = await this.analysisService.retryFailed(
			this.captureService.images,
			existingItems
		);

		// Check if cancelled (status may have changed)
		if (
			attemptId !== this._analysisAttemptId ||
			generation !== this.contextGeneration ||
			this._status !== 'analyzing' ||
			result.cancelled
		) {
			log.debug('Retry was cancelled or status changed during processing');
			return;
		}

		if (result.success) {
			this.reviewService.setDetectedItems(result.items);

			// Check if there are still failures
			if (result.failedCount > 0) {
				if (result.error) this._error = result.error;
				this._status = 'partial_analysis';
				log.warn(
					`Retry complete with remaining failures: ${result.items.length} total items, ${result.failedCount} image(s) still failed`
				);
			} else {
				this._status = 'reviewing';
				log.info(
					`Retry complete! All images successfully analyzed, ${result.items.length} total item(s)`
				);
			}
		} else {
			// If retry completely failed, go back to partial_analysis state
			this._error = result.error || 'Retry failed';
			this._status = 'partial_analysis';
			log.error(`Retry failed: ${this._error}`);
		}

		this.retryStartStatuses = null;
		// Persist after retry completes
		// IMPORTANT: Await persist to ensure data is saved before user can close tab
		await this.persistAsync();
	}

	/** Continue to review with only successfully analyzed items */
	async continueWithSuccessful(): Promise<void> {
		log.info('ScanWorkflow.continueWithSuccessful() called');

		if (this._status !== 'partial_analysis') {
			log.warn('Not in partial_analysis state, ignoring continue request');
			return;
		}

		const itemCount = this.reviewService.detectedItems.length;
		if (itemCount === 0) {
			log.warn('No items to review, returning to capture');
			this._error = 'No items were successfully detected';
			this._status = 'capturing';
			return;
		}

		log.info(`Continuing with ${itemCount} successfully detected item(s)`);
		this._status = 'reviewing';
		this._error = null;

		// Persist immediately after transitioning to reviewing state
		await this.persistAsync();
	}

	/** Remove failed images and continue with successful ones */
	async removeFailedImages(): Promise<void> {
		log.info('ScanWorkflow.removeFailedImages() called');

		if (this._status !== 'partial_analysis') {
			log.warn('Not in partial_analysis state, ignoring remove request');
			return;
		}

		const failedIndices = this.analysisService.getFailedIndices();
		if (failedIndices.length === 0) {
			log.warn('No failed images to remove');
			await this.continueWithSuccessful();
			return;
		}

		log.info(`Removing ${failedIndices.length} failed image(s)`);

		// Update sourceImageIndex on detected items before removing images
		// This adjusts indices so they point to the correct images after removal
		this.reviewService.updateSourceImageIndices(failedIndices);

		// Remove images in reverse order to preserve indices during removal
		for (let i = failedIndices.length - 1; i >= 0; i--) {
			const index = failedIndices[i];
			this.captureService.removeImage(index);
		}

		// Re-index imageStatuses to match new image array positions
		const oldStatuses = this.analysisService.imageStatuses;
		const newStatuses: Record<number, (typeof oldStatuses)[number]> = {};

		// Build mapping: for each old index, calculate new index after removals
		const sortedRemovedIndices = [...failedIndices].sort((a, b) => a - b);
		for (const [oldIndexStr, status] of Object.entries(oldStatuses)) {
			const oldIndex = parseInt(oldIndexStr, 10);

			// Skip failed indices (they're being removed)
			if (sortedRemovedIndices.includes(oldIndex)) continue;

			// Calculate new index: subtract count of removed indices below this one
			let newIndex = oldIndex;
			for (const removed of sortedRemovedIndices) {
				if (removed < oldIndex) {
					newIndex--;
				}
			}
			newStatuses[newIndex] = status;
		}
		this.analysisService.imageStatuses = newStatuses;

		log.info(`Removed ${failedIndices.length} failed image(s), continuing with successful items`);
		await this.continueWithSuccessful();
	}

	/** Cancel ongoing analysis */
	async cancelAnalysis(): Promise<void> {
		if (this.resumingAnalysis) {
			visionSession.cancelWaiting();
			this.resumingAnalysis = false;
		}
		this._analysisAttemptId++;
		this.analysisService.cancel();
		if (this._status === 'analyzing') {
			const wasRetry = this.retryStartStatuses !== null;
			if (this.retryStartStatuses) {
				this.analysisService.imageStatuses = this.retryStartStatuses;
			}
			this.retryStartStatuses = null;
			// If we had some successful items before cancellation, go to partial_analysis
			// Otherwise go back to capturing
			if (this.reviewService.detectedItems.length > 0) {
				this._status = 'partial_analysis';
			} else {
				this._status = 'capturing';
			}
			this.analysisService.clearProgress(wasRetry);

			// Persist after cancellation to save the current state
			await this.persistAsync();
		}
	}

	/** Clear analysis progress (called when animation completes) */
	clearAnalysisProgress(expectedAttemptId?: number): void {
		if (expectedAttemptId !== undefined && expectedAttemptId !== this._analysisAttemptId) return;
		this.analysisService.clearProgress();
	}

	get analysisAttemptId(): number {
		return this._analysisAttemptId;
	}

	/** Check if analysis is in progress */
	get isAnalyzing(): boolean {
		return this._status === 'analyzing';
	}

	// =========================================================================
	// REVIEW ACTIONS (delegated to ReviewService)
	// =========================================================================

	/** Get current item being reviewed */
	get currentItem(): DeepReadonly<ReviewItem> | null {
		return this.reviewService.currentItem;
	}

	get activeReviewDraft(): DeepReadonly<ReviewItem> | null {
		return this.reviewService.activeDraft;
	}

	beginReviewDraft(): void {
		this.reviewService.beginDraft();
		if (!this.isEditingFailedItem) this.schedulePersist();
	}

	updateReviewDraft(updates: Partial<ReviewItem>, identity = this.currentItem?.reviewId): void {
		if (this.reviewService.updateDraft(updates, identity) && !this.isEditingFailedItem)
			this.schedulePersist();
	}

	discardReviewDraft(): void {
		this.reviewService.discardDraft();
		if (!this.isEditingFailedItem) this.schedulePersist();
	}

	/** Update the current item being reviewed */
	updateCurrentItem(updates: Partial<ReviewItem>): void {
		this.reviewService.updateCurrentItem(updates);
	}

	/** Navigate to previous item */
	previousItem(): void {
		this.reviewService.previousItem();
	}

	/** Navigate to next item */
	nextItem(): void {
		this.reviewService.nextItem();
	}

	/** Skip current item and move to next */
	async skipItem(): Promise<void> {
		const result = this.reviewService.skipCurrentItem();
		if (result === 'empty') {
			await this.backToCapture();
		} else if (result === 'complete') {
			await this.finishReview();
		} else await this.persistAsync();
	}

	/** Confirm current item and move to next */
	async confirmItem(item: ReviewItem): Promise<void> {
		if (this._status !== 'reviewing' || item.reviewId !== this.currentItem?.reviewId) return;
		const validationError = itemValidationError(item);
		if (validationError) {
			this._error = validationError;
			return;
		}
		if (this.failedItemEditIndex !== null) {
			const editIndex = this.failedItemEditIndex;
			if (this.reviewService.replaceConfirmedItem(editIndex, item)) {
				this.reviewService.discardDraft();
				this.failedItemEditIndex = null;
				this._status = 'confirming';
				await this.persistAsync();
			}
			return;
		}

		const hasMore = this.reviewService.confirmCurrentItem(item);
		if (!hasMore) {
			await this.finishReview();
		} else await this.persistAsync();
	}

	/** Confirm all remaining items from current index onwards */
	async confirmAllRemainingItems(currentItemOverride?: ReviewItem): Promise<number> {
		const remaining = this.reviewService.detectedItems.slice(this.reviewService.currentReviewIndex);
		if (
			remaining.some((item, index) =>
				itemValidationError(index === 0 && currentItemOverride ? currentItemOverride : item)
			)
		) {
			this._error = 'Fix the invalid item fields before confirming.';
			return 0;
		}
		const count = this.reviewService.confirmAllRemainingItems(currentItemOverride);
		await this.finishReview();
		return count;
	}

	/** Finish review and move to confirmation */
	async finishReview(): Promise<void> {
		if (!this.reviewService.hasConfirmedItems) {
			this._error = 'Please confirm at least one item';
			return;
		}
		this._status = 'confirming';

		// Persist after moving to confirmation state
		await this.persistAsync();
	}

	/** Return to capture mode from review */
	async backToCapture(): Promise<void> {
		this._status = 'capturing';
		this.reviewService.reset();
		this._error = null;

		// Persist the state change
		await this.persistAsync();
	}

	// =========================================================================
	// CONFIRMATION ACTIONS (delegated to ReviewService)
	// =========================================================================

	/** Remove a confirmed item */
	async removeConfirmedItem(index: number): Promise<void> {
		this.reviewService.removeConfirmedItem(index);
		if (!this.reviewService.hasConfirmedItems) {
			this._status = 'capturing';
		}

		// Persist after removal
		await this.persistAsync();
	}

	/** Edit a confirmed item (move back to review) */
	async editConfirmedItem(index: number): Promise<void> {
		const item = this.reviewService.editConfirmedItem(index);
		if (item) {
			this._status = 'reviewing';

			// Persist the state change
			await this.persistAsync();
		}
	}

	/** Open one failed submission in the existing item editor without changing list indexes. */
	async editFailedItem(index: number): Promise<void> {
		if (this.submissionService.itemStatuses[index] !== 'failed') return;

		const item = this.reviewService.stageConfirmedItemForEdit(index);
		if (!item) return;

		// The focused edit is ephemeral. Keep the last persisted summary as the
		// reload recovery point and prevent an already scheduled autosave from
		// writing the staged review state.
		if (this._persistTimeout) {
			clearTimeout(this._persistTimeout);
			this._persistTimeout = null;
		}
		this.failedItemEditIndex = index;
		this._status = 'reviewing';
	}

	/** Cancel a failed-item edit and return to the unchanged submission summary. */
	async cancelFailedItemEdit(): Promise<void> {
		if (this.failedItemEditIndex === null) return;

		this.failedItemEditIndex = null;
		this.reviewService.discardDraft();
		this._status = 'confirming';
		await this.persistAsync();
	}

	/** Whether review is currently editing an item that failed submission. */
	get isEditingFailedItem(): boolean {
		return this.failedItemEditIndex !== null;
	}

	// =========================================================================
	// SUBMISSION (delegated to SubmissionService)
	// =========================================================================

	/**
	 * Submit all confirmed items to Homebox.
	 * @param options.validateAuth - If true, validate auth token before submitting (default: true)
	 * @returns Object with success, counts, and sessionExpired flag
	 */
	async submitAll(options?: { validateAuth?: boolean }): Promise<{
		success: boolean;
		successCount: number;
		partialSuccessCount: number;
		failCount: number;
		sessionExpired: boolean;
	}> {
		const generation = this.contextGeneration;
		if (!captureSessionScope()) {
			throw new Error('Cannot submit without a verified Homebox context and collection');
		}
		const items = this.reviewService.confirmedItems;

		if (items.length === 0) {
			this._error = 'No items to submit';
			return {
				success: false,
				successCount: 0,
				partialSuccessCount: 0,
				failCount: 0,
				sessionExpired: false,
			};
		}

		if (items.some((item) => itemValidationError(item))) {
			this._error = 'Fix the invalid item fields before submitting.';
			return {
				success: false,
				successCount: 0,
				partialSuccessCount: 0,
				failCount: items.length,
				sessionExpired: false,
			};
		}

		this._status = 'submitting';
		this._error = null;

		const result = await this.submissionService.submitAll(
			items,
			this._locationId,
			this._parentItemId,
			{ ...options, onCheckpoint: () => this.persistAsync() }
		);
		if (generation !== this.contextGeneration) return result;

		if (result.sessionExpired) {
			await this.persistAsync();
			return result;
		}

		// Handle results
		if (result.failCount > 0 && result.successCount === 0 && result.partialSuccessCount === 0) {
			this._error = 'All items failed to create';
			this._status = 'confirming';
		} else if (result.failCount > 0) {
			this._error = `Created ${result.successCount + result.partialSuccessCount} items, ${result.failCount} failed`;
			// Keep status as 'submitting' to show per-item status UI
		} else if (result.partialSuccessCount > 0) {
			this._error = `${result.partialSuccessCount} item(s) created with incomplete details or attachments`;
			this.submissionService.saveResult(items, this._locationName, this._locationId);
			this._status = 'complete';
			await this.completeDraft();
		} else if (result.success) {
			this.submissionService.saveResult(items, this._locationName, this._locationId);
			this._status = 'complete';
			await this.completeDraft();
		}

		if (this._status !== 'complete') await this.persistAsync();
		return result;
	}

	/**
	 * Retry only failed items.
	 * @returns Object with success flag, counts, and sessionExpired flag
	 */
	async retryFailed(): Promise<{
		success: boolean;
		successCount: number;
		partialSuccessCount: number;
		failCount: number;
		sessionExpired: boolean;
	}> {
		const generation = this.contextGeneration;
		if (!captureSessionScope()) {
			throw new Error('Cannot submit without a verified Homebox context and collection');
		}
		const items = this.reviewService.confirmedItems;

		if (!this.submissionService.hasFailedItems()) {
			return {
				success: true,
				successCount: 0,
				partialSuccessCount: 0,
				failCount: 0,
				sessionExpired: false,
			};
		}

		this._error = null;

		const result = await this.submissionService.retryFailed(
			items,
			this._locationId,
			this._parentItemId,
			() => this.persistAsync()
		);
		if (generation !== this.contextGeneration) return result;

		if (result.sessionExpired) {
			await this.persistAsync();
			return result;
		}

		// Check if all items are now successful
		if (this.submissionService.allItemsSuccessful()) {
			this.submissionService.saveResult(items, this._locationName, this._locationId);
			this._status = 'complete';
			await this.completeDraft();
		} else if (result.failCount > 0) {
			this._error = `Retried: ${result.successCount + result.partialSuccessCount} succeeded, ${result.failCount} still failing`;
		}

		if (this._status !== 'complete') await this.persistAsync();
		return result;
	}

	/** Check if there are any failed items */
	hasFailedItems(): boolean {
		return this.submissionService.hasFailedItems();
	}

	/** Check if all items were successfully submitted */
	allItemsSuccessful(): boolean {
		return this.submissionService.allItemsSuccessful();
	}

	// =========================================================================
	// SESSION PERSISTENCE (Crash Recovery)
	// =========================================================================

	/**
	 * Persist current workflow state to IndexedDB and wait for completion.
	 *
	 * Use this when the data MUST be saved before continuing
	 * (e.g., after analysis completes before navigation can occur).
	 */
	async persistAsync(): Promise<void> {
		if (this.isEditingFailedItem) return;
		if (this._persistTimeout) {
			clearTimeout(this._persistTimeout);
			this._persistTimeout = null;
		}
		// Don't persist terminal states
		if (this._status === 'idle' || this._status === 'complete') {
			return;
		}

		await this._doPersist(true);
	}

	private async serverState(session: StoredSession): Promise<StoredSession> {
		// eslint-disable-next-line svelte/prefer-svelte-reactivity -- Local upload cache does not affect UI state
		const uploads = new Map<string, Promise<string>>();
		const saveRequired = (value: string): Promise<string> => {
			let upload = uploads.get(value);
			if (!upload) {
				upload = drafts.derivedUpload(session.id, value);
				uploads.set(value, upload);
			}
			return upload;
		};
		const save = async (value?: string): Promise<string | undefined> =>
			value ? saveRequired(value) : undefined;
		const items = async <T extends StoredSession['detectedItems'][number]>(
			values: T[]
		): Promise<T[]> =>
			Promise.all(
				values.map(
					async (item) =>
						({
							...item,
							compressedDataUrl: await save(item.compressedDataUrl),
							compressedAdditionalDataUrls: item.compressedAdditionalDataUrls
								? await Promise.all(item.compressedAdditionalDataUrls.map(saveRequired))
								: undefined,
							customThumbnail: await save(item.customThumbnail),
							thumbnailTransform: item.thumbnailTransform
								? {
										...item.thumbnailTransform,
										dataUrl: (await save(item.thumbnailTransform.dataUrl ?? undefined)) ?? null,
									}
								: undefined,
						}) as T
				)
			);
		return {
			...session,
			images: session.images.map((image) => ({ ...image, dataUrl: '', additionalDataUrls: [] })),
			extraPhotos: session.extraPhotos?.map((photo) => ({ ...photo, dataUrl: '' })),
			detectedItems: await items(session.detectedItems),
			confirmedItems: await items(session.confirmedItems),
			activeReviewDraft: session.activeReviewDraft
				? (await items([session.activeReviewDraft]))[0]
				: undefined,
		};
	}

	private async syncServer(session: StoredSession, strict = false): Promise<void> {
		const allIds = session.images.flatMap((image) => [image.id, ...(image.additionalIds ?? [])]);
		if (!allIds.length) return;
		if (allIds.some((id) => !this.acceptedPhotoIds.has(id))) {
			if (strict) throw new Error('Original photos must be saved before continuing.');
			return;
		}
		const generation = this.contextGeneration;
		const write = this.serverWrite.then(async () => {
			if (generation !== this.contextGeneration) return;
			const remote = await drafts.create(session.id, session.packingSession);
			for (const photo of session.extraPhotos ?? []) {
				if (!this.acceptedPhotoIds.has(photo.id)) {
					await drafts.upload(
						session.id,
						photo.id,
						await dataUrlToFile(photo.dataUrl, photo.filename, photo.mimeType)
					);
					this.acceptedPhotoIds.add(photo.id);
				}
			}
			const state = await this.serverState(session);
			if (
				visionSession.serverRevision !== null &&
				remote.revision !== visionSession.serverRevision
			) {
				throw new Error('Draft changed in another tab. Reopen it before saving.');
			}
			const updated = await drafts.update(session.id, remote.revision, state);
			if (generation === this.contextGeneration) {
				visionSession.serverRevision = updated.revision;
				this.latestDraft = updated;
			}
		});
		this.serverWrite = write.catch(() => {});
		await write;
	}

	/**
	 * Internal persist implementation - serializes and saves to IndexedDB.
	 */
	private async _doPersist(strict = false): Promise<void> {
		if (this.pending && this._status !== 'complete') return;
		if (this.isEditingFailedItem) return;
		const attempt = ++this.persistAttempt;
		const generation = this.contextGeneration;
		const revision = this.saveRevision;
		this._saveState = 'saving';
		const write = this.persistQueue.then(async () => {
			if (generation !== this.contextGeneration || (!strict && attempt !== this.persistAttempt))
				return;
			if (this.pending && this._status !== 'complete') return;
			await this.writeSession(strict);
		});
		this.persistQueue = write.catch(() => {});
		const current = () =>
			generation === this.contextGeneration &&
			revision === this.saveRevision &&
			attempt === this.persistAttempt;
		try {
			await write;
			if (current()) this._saveState = 'saved';
		} catch (error) {
			if (current()) this._saveState = 'error';
			if (strict) throw error;
		}
	}

	private async writeSession(strict: boolean): Promise<void> {
		log.debug('_doPersist: Starting session persistence...');
		const scope = sessionPersistence.captureSessionScope();
		const generation = this.contextGeneration;
		if (!scope) {
			throw new Error('Verified collection is not available');
		}

		try {
			// Step 1: Serialize images (convert File objects to base64)
			log.debug(`_doPersist: Serializing ${this.captureService.images.length} image(s)...`);
			const images = await Promise.all(this.captureService.images.map(serializeImage));
			// eslint-disable-next-line svelte/prefer-svelte-reactivity -- Snapshot lookup does not affect UI state
			const captureIds = new Set<string>();
			this.captureService.images.forEach((image, index) => {
				this.photoIds.set(image.file, images[index].id);
				captureIds.add(images[index].id);
				image.additionalFiles?.forEach((file, additionalIndex) => {
					const id = images[index].additionalIds?.[additionalIndex];
					if (id) {
						this.photoIds.set(file, id);
						captureIds.add(id);
					}
				});
			});
			const extraPhotos: NonNullable<StoredSession['extraPhotos']> = [];
			const photoId = async (file: File): Promise<string> => {
				let id = this.photoIds.get(file);
				if (!id) {
					id = createUuidV4();
					this.photoIds.set(file, id);
				}
				if (!captureIds.has(id) && !extraPhotos.some((photo) => photo.id === id)) {
					const source = originalPhoto(file);
					const photo = { id, filename: source.name, mimeType: source.type, dataUrl: '' };
					extraPhotos.push(photo);
					photo.dataUrl = await fileToDataUrl(source);
				}
				return id;
			};
			const serializeItem = async (item: ReviewItem | ConfirmedItem) => ({
				...('confirmed' in item ? serializeConfirmedItem(item) : serializeReviewItem(item)),
				originalPhotoId: item.originalFile ? await photoId(item.originalFile) : null,
				additionalPhotoIds: await Promise.all((item.additionalImages ?? []).map(photoId)),
			});
			log.debug(`_doPersist: Images serialized successfully`);

			// Step 2: Serialize review items (strip File references)
			// Use JSON.parse/stringify to deep-unwrap any Svelte 5 $state proxies
			// that might remain after serialization (proxies are not cloneable by IndexedDB)
			log.debug(
				`_doPersist: Serializing ${this.reviewService.detectedItems.length} detected, ${this.reviewService.confirmedItems.length} confirmed items...`
			);
			const detectedItems = JSON.parse(
				JSON.stringify(await Promise.all(this.reviewService.detectedItems.map(serializeItem)))
			);
			const confirmedItems = JSON.parse(
				JSON.stringify(await Promise.all(this.reviewService.confirmedItems.map(serializeItem)))
			);
			log.debug('_doPersist: Review items serialized successfully');

			// Step 3: Generate or reuse session metadata
			const now = Date.now();
			if (this._persistedCreatedAt === null) {
				this._persistedCreatedAt = now;
			}
			if (this._persistedSessionId === null) {
				this._persistedSessionId = visionSession.draftId;
				log.info(`New session created: ${this._persistedSessionId}`);
			}

			// Step 4: Deep-unwrap imageStatuses to ensure no proxies remain
			log.debug(
				`_doPersist: Unwrapping imageStatuses with ${Object.keys(this.analysisService.imageStatuses).length} entries...`
			);
			const imageStatuses = JSON.parse(JSON.stringify(this.analysisService.imageStatuses));
			log.debug('_doPersist: imageStatuses unwrapped successfully');

			// Step 5: Build session object
			const session: StoredSession = {
				id: this._persistedSessionId,
				analysisRevision:
					this._status === 'analyzing' ? visionSession.nextRevision : visionSession.revision,
				createdAt: this._persistedCreatedAt,
				updatedAt: now,
				status: this._status,
				locationId: this._locationId,
				locationName: this._locationName,
				locationPath: this._locationPath,
				parentItemId: this._parentItemId,
				packingSession: this.packingSession,
				parentItemName: this._parentItemName,
				images,
				extraPhotos,
				detectedItems,
				confirmedItems,
				currentReviewIndex: this.reviewService.currentReviewIndex,
				imageStatuses,
				activeReviewDraft: this.reviewService.activeDraft
					? JSON.parse(JSON.stringify(await serializeItem(this.reviewService.activeDraft)))
					: undefined,
				submission:
					JSON.parse(JSON.stringify(this.submissionService.snapshot() ?? null)) ?? undefined,
			};
			log.debug('_doPersist: Session object built, saving to IndexedDB...');

			// Step 6: Save to IndexedDB
			if (generation !== this.contextGeneration) {
				log.debug('_doPersist: Context changed during serialization, discarding stale write');
				return;
			}
			const pending =
				session.status === 'capturing' &&
				[...captureIds].some((id) => !this.acceptedPhotoIds.has(id));
			const local =
				pending && visionSession.serverRevision !== null
					? { ...session, pendingCaptureRevision: visionSession.serverRevision }
					: session;
			await sessionPersistence.save(local, scope, true);
			if (generation !== this.contextGeneration) return;
			await this.syncServer(session, strict);
			log.debug(
				`_doPersist: SUCCESS - status=${this._status}, images=${images.length}, detected=${detectedItems.length}, confirmed=${confirmedItems.length}`
			);
		} catch (error) {
			// Non-critical - log but don't disrupt workflow
			// Extract meaningful error info for logging (avoids minified stack traces)
			const errorMessage = error instanceof Error ? error.message : String(error);
			const errorName = error instanceof Error ? error.name : 'Unknown';
			const errorStack = error instanceof Error ? error.stack : undefined;
			log.error(`_doPersist: FAILED - [${errorName}] ${errorMessage}`);
			if (errorStack) {
				log.debug(`_doPersist: Stack trace: ${errorStack}`);
			}
			throw error;
		}
	}

	private async importLegacy(session: StoredSession): Promise<ServerDraft> {
		for (const image of session.images) {
			image.additionalIds ??= image.additionalDataUrls?.map(() => createUuidV4()) ?? [];
		}
		await sessionPersistence.save(session, sessionPersistence.captureSessionScope(), true);
		const remote = await drafts.create(session.id, session.packingSession);
		return this.uploadCapture(session, remote);
	}

	private async uploadCapture(session: StoredSession, remote: ServerDraft): Promise<ServerDraft> {
		const generation = this.contextGeneration;
		const upload = async (id: string, url: string, name: string, mime?: string) => {
			if (remote.photos.some((photo) => photo.id === id)) return;
			if (!url.startsWith('data:')) throw new Error('Missing local photo data');
			const file = await dataUrlToFile(url, name, mime);
			if (generation !== this.contextGeneration)
				throw new Error('The collection changed during photo upload');
			await drafts.upload(session.id, id, file);
		};
		for (const image of session.images) {
			await upload(image.id, image.dataUrl, image.filename, image.mimeType);
			for (const [index, dataUrl] of (image.additionalDataUrls ?? []).entries()) {
				const photoId = image.additionalIds?.[index];
				if (!photoId) throw new Error('Additional photo ID is missing');
				await upload(
					photoId,
					dataUrl,
					image.additionalFilenames?.[index] ?? `additional_${index}.jpg`,
					image.additionalMimeTypes?.[index]
				);
			}
		}
		for (const photo of session.extraPhotos ?? []) {
			await upload(photo.id, photo.dataUrl, photo.filename, photo.mimeType);
		}
		if (generation !== this.contextGeneration)
			throw new Error('The collection changed during photo upload');
		const state = await this.serverState(session);
		if (generation !== this.contextGeneration)
			throw new Error('The collection changed during photo upload');
		return drafts.update(session.id, remote.revision, state);
	}

	private pendingCapture(draft: ServerDraft): StoredSession | null {
		const local = this.legacyRecovery;
		if (
			draft.confirmed ||
			draft.state.status !== 'capturing' ||
			local?.status !== 'capturing' ||
			local.id !== draft.id ||
			local.pendingCaptureRevision !== draft.revision
		)
			return null;
		return local;
	}

	private async hydrateServer(draft: ServerDraft): Promise<StoredSession> {
		const state = draft.state as StoredSession;
		if (!state.id || !Array.isArray(state.images) || !state.status) {
			throw new Error('Server draft has no recoverable state');
		}
		const photos = new Map(draft.photos.map((photo) => [photo.id, photo]));
		const images: StoredSession['images'] = [];
		for (const image of state.images) {
			const primary = photos.get(image.id);
			if (!primary) throw new Error('Server draft is missing an original photo');
			const file = await drafts.original(draft.id, image.id, primary);
			const additionalDataUrls: string[] = [];
			for (const id of image.additionalIds ?? []) {
				const photo = photos.get(id);
				if (!photo) throw new Error('Server draft is missing an additional photo');
				additionalDataUrls.push(await fileToDataUrl(await drafts.original(draft.id, id, photo)));
			}
			images.push({ ...image, dataUrl: await fileToDataUrl(file), additionalDataUrls });
		}
		const extraPhotos = await Promise.all(
			(state.extraPhotos ?? []).map(async (photo) => {
				const metadata = photos.get(photo.id);
				if (!metadata) throw new Error('Server draft is missing a review photo');
				return {
					...photo,
					dataUrl: await fileToDataUrl(await drafts.original(draft.id, photo.id, metadata)),
				};
			})
		);
		const withOriginal = async <T extends StoredSession['detectedItems'][number]>(
			items: T[]
		): Promise<T[]> =>
			Promise.all(
				items.map(
					async (item) =>
						({
							...item,
							compressedDataUrl: item.compressedDataUrl
								? await drafts.derived(draft.id, item.compressedDataUrl)
								: undefined,
							compressedAdditionalDataUrls: item.compressedAdditionalDataUrls
								? await Promise.all(
										item.compressedAdditionalDataUrls.map((value) =>
											drafts.derived(draft.id, value)
										)
									)
								: undefined,
							customThumbnail: item.customThumbnail
								? await drafts.derived(draft.id, item.customThumbnail)
								: undefined,
							thumbnailTransform: item.thumbnailTransform
								? {
										...item.thumbnailTransform,
										dataUrl: item.thumbnailTransform.dataUrl
											? await drafts.derived(draft.id, item.thumbnailTransform.dataUrl)
											: null,
									}
								: undefined,
						}) as T
				)
			);
		return {
			...state,
			images,
			extraPhotos,
			detectedItems: await withOriginal(state.detectedItems ?? []),
			confirmedItems: await withOriginal(state.confirmedItems ?? []),
			activeReviewDraft: state.activeReviewDraft
				? (await withOriginal([state.activeReviewDraft]))[0]
				: undefined,
		};
	}

	private summaryFromServer(draft: ServerDraft): sessionPersistence.SessionSummary {
		const pending = this.pendingCapture(draft);
		const state = pending ?? draft.state;
		return {
			ageText: pending ? 'with photos on this device' : 'from the server',
			imageCount: state.images?.length ?? draft.photos.length,
			locationName: state.locationName ?? null,
			status: state.status ?? 'capturing',
			confirmedCount: state.confirmedItems?.length ?? 0,
		};
	}

	/**
	 * Recover workflow state from IndexedDB.
	 * Returns true if recovery was successful.
	 */
	async recover(): Promise<boolean> {
		const scope = captureSessionScope();
		const generation = this.contextGeneration;
		if (!scope) return false;
		try {
			if (this.serverRecovery) {
				const pending = this.pendingCapture(this.serverRecovery);
				if (pending) {
					const session = { ...pending };
					delete session.pendingCaptureRevision;
					const updated = await this.uploadCapture(session, this.serverRecovery);
					if (generation !== this.contextGeneration) return false;
					this.serverRecovery = updated;
				}
			}
			const receipt = this.serverRecovery?.confirmed
				? await saves.read(this.serverRecovery.id)
				: null;
			if (generation !== this.contextGeneration) return false;
			const session = this.serverRecovery
				? await this.hydrateServer(this.serverRecovery)
				: await sessionPersistence.load(scope);
			if (!session) {
				return false;
			}
			if (generation !== this.contextGeneration) return false;

			log.info(`Recovering session: status=${session.status}, images=${session.images.length}`);

			// Restore location state
			this._locationId = session.locationId;
			this._locationName = session.locationName;
			this._locationPath = session.locationPath;
			const box = this.serverRecovery?.packing;
			if (box && box.box_id !== session.parentItemId)
				throw new Error('Review the original box before continuing.');
			this.packingSession = this.serverRecovery ? box?.session_id : session.packingSession;
			this._parentItemId = session.parentItemId;
			this._parentItemName = session.parentItemName;

			// Deserialize images (convert base64 back to File objects)
			const images = await Promise.all(session.images.map(deserializeImage));
			if (generation !== this.contextGeneration) return false;
			this.captureService.images = images;
			// eslint-disable-next-line svelte/prefer-svelte-reactivity -- Recovery lookup does not affect UI state
			const photos = new Map<string, File>();
			for (const image of images) {
				if (image.id) photos.set(image.id, image.file);
				image.additionalFiles?.forEach((file, index) => {
					const id = image.additionalIds?.[index];
					if (id) photos.set(id, file);
				});
			}
			for (const photo of session.extraPhotos ?? []) {
				photos.set(
					photo.id,
					await restorePreview(await dataUrlToFile(photo.dataUrl, photo.filename, photo.mimeType))
				);
			}
			for (const [id, file] of photos) this.photoIds.set(file, id);

			// Deserialize review items
			if (session.detectedItems.length > 0) {
				const detectedItems = await Promise.all(
					session.detectedItems.map((item) =>
						deserializeReviewItem(item, photos, images[item.sourceImageIndex])
					)
				);
				if (generation !== this.contextGeneration) return false;
				this.reviewService.setDetectedItems(detectedItems);
			}
			if (session.confirmedItems.length > 0) {
				const confirmedItems = await Promise.all(
					session.confirmedItems.map((item) =>
						deserializeConfirmedItem(item, photos, images[item.sourceImageIndex])
					)
				);
				if (generation !== this.contextGeneration) return false;
				// Restore confirmed items directly (not via confirmCurrentItem which affects navigation)
				this.reviewService.setConfirmedItems(confirmedItems);
			}

			// Restore review index
			if (session.currentReviewIndex > 0) {
				this.reviewService.setCurrentReviewIndex(session.currentReviewIndex);
			}
			const draft = session.activeReviewDraft;
			const restored = draft
				? await deserializeReviewItem(draft, photos, images[draft.sourceImageIndex])
				: undefined;
			if (generation !== this.contextGeneration) return false;
			this.reviewService.restoreDraft(restored);
			this._saveState = 'saved';

			// Restore image statuses (for partial_analysis recovery)
			if (session.imageStatuses) {
				this.analysisService.imageStatuses = session.imageStatuses;
			}

			// Restore status - handle mid-analysis state
			if (session.submission) this.submissionService.restore(session.submission);

			if (session.status === 'analyzing') {
				// If crashed during analysis, go back to capturing
				this._status = 'capturing';
			} else if (session.status === 'submitting') {
				// No request is running after recovery. Show the saved row outcomes.
				this._status = 'confirming';
			} else {
				this._status = session.status;
			}

			this._error = null;

			// Cache timestamps and ID for future persist() calls
			this._persistedCreatedAt = session.createdAt;
			this._persistedSessionId = session.id;
			const history = this.serverRecovery?.jobs ?? [];
			const jobs =
				session.status === 'analyzing'
					? history.filter((job) => job.analysis_revision === session.analysisRevision)
					: [];
			this.resumingAnalysis = jobs.length > 0;
			visionSession.restore(
				session.id,
				Math.max(session.analysisRevision ?? 0, ...history.map((job) => job.analysis_revision)),
				jobs
			);
			this.latestDraft = this.serverRecovery;
			this.receipt = receipt;
			this.pending = receipt ? confirmationData(receipt) : null;
			if (receipt) this._status = 'confirming';
			if (this.serverRecovery) {
				visionSession.serverRevision = this.serverRecovery.revision;
				this.acceptedPhotoIds = new Set(this.serverRecovery.photos.map((photo) => photo.id));
			}

			log.info('Session recovered successfully');
			return true;
		} catch (error) {
			// Extract meaningful error info for logging (avoids minified stack traces)
			const errorMessage = error instanceof Error ? error.message : String(error);
			const errorName = error instanceof Error ? error.name : 'Unknown';
			log.error(`Failed to recover session: [${errorName}] ${errorMessage}`);
			// Keep both copies for explicit recovery after a transient failure.
			return false;
		}
	}

	/**
	 * Check if a recoverable session exists.
	 */
	async hasRecoverableSession(): Promise<boolean> {
		const generation = this.contextGeneration;
		let local = await sessionPersistence.load();
		if (generation !== this.contextGeneration) return false;
		this.serverRecovery = null;
		this.serverRecoveries = [];
		this.legacyRecovery = local;
		try {
			const remote = await drafts.list();
			if (generation !== this.contextGeneration) return false;
			if (
				local &&
				remote.some((draft) => draft.id === local?.id && draft.state.status === 'complete')
			) {
				await sessionPersistence.clear();
				if (generation !== this.contextGeneration) return false;
				local = null;
				this.legacyRecovery = null;
			}
			this.serverRecoveries = remote.filter(
				(draft) => draft.state.images?.length && draft.state.status !== 'complete'
			);
			this.serverRecovery = this.serverRecoveries[0] ?? null;
			if (local && !this.serverRecovery) {
				const imported = await this.importLegacy(local);
				if (generation !== this.contextGeneration) return false;
				this.serverRecovery = imported;
				this.serverRecoveries = [this.serverRecovery];
			}
		} catch (error) {
			log.warn('Could not read or import server drafts', error);
		}
		return generation === this.contextGeneration && (!!this.serverRecovery || !!local);
	}

	/**
	 * Get summary of recoverable session for UI display.
	 */
	async getRecoverySummary(): Promise<sessionPersistence.SessionSummary | null> {
		return this.serverRecovery
			? this.summaryFromServer(this.serverRecovery)
			: sessionPersistence.getSessionSummary();
	}

	async getLegacyRecoverySummary(): Promise<sessionPersistence.SessionSummary | null> {
		if (
			!this.serverRecovery ||
			!this.legacyRecovery ||
			this.serverRecoveries.some((draft) => draft.id === this.legacyRecovery?.id)
		)
			return null;
		return sessionPersistence.getSessionSummary();
	}

	async deleteServerDraft(id: string): Promise<void> {
		const generation = this.contextGeneration;
		await drafts.remove(id);
		if (generation !== this.contextGeneration) return;
		this.serverRecoveries = this.serverRecoveries.filter((draft) => draft.id !== id);
		if (this.serverRecovery?.id === id) this.serverRecovery = this.serverRecoveries[0] ?? null;
		if (this.legacyRecovery?.id === id) {
			this.legacyRecovery = null;
			await this.clearPersistedSession();
		}
	}

	getServerRecoveryOptions() {
		return this.serverRecoveries.map((draft) => ({
			id: draft.id,
			summary: this.summaryFromServer(draft),
			recoverable: draft.recovery_version === 1,
			confirmed: draft.confirmed,
			jobs:
				draft.state.status === 'analyzing'
					? (draft.jobs ?? []).filter(
							(job) => job.analysis_revision === draft.state.analysisRevision
						)
					: [],
		}));
	}

	selectServerRecovery(id: string): void {
		this.serverRecovery = this.serverRecoveries.find((draft) => draft.id === id) ?? null;
	}

	async recoverLegacy(): Promise<boolean> {
		if (!this.legacyRecovery) return false;
		const generation = this.contextGeneration;
		const draft = await this.importLegacy(this.legacyRecovery);
		if (generation !== this.contextGeneration) return false;
		this.serverRecovery = draft;
		this.serverRecoveries.push(this.serverRecovery);
		return this.recover();
	}

	/**
	 * Clear the persisted session from IndexedDB.
	 */
	async clearPersistedSession(): Promise<void> {
		const scope = captureSessionScope();
		if (scope) {
			await this.persistQueue;
			await sessionPersistence.clear(scope);
		}
	}

	private async completeDraft(): Promise<void> {
		await this._doPersist(true);
		await this.clearPersistedSession();
	}

	// =========================================================================
	// RESET
	// =========================================================================

	/** Reset workflow to initial state */
	reset(clearPersisted = true): void {
		const scope = captureSessionScope();
		this.contextGeneration++;
		visionSession.reset();
		this.packingSession = undefined;
		this.saveRevision++;
		this._saveState = 'saved';
		// Cancel any pending debounced persist to prevent stale writes after reset
		if (this._persistTimeout) {
			clearTimeout(this._persistTimeout);
			this._persistTimeout = null;
		}
		this._analysisAttemptId++;
		this.analysisService.invalidateContext();
		this.retryStartStatuses = null;
		this.analysisService.clearProgress();
		this.captureService.clear();
		this.reviewService.reset();
		this.submissionService.reset();
		this.failedItemEditIndex = null;
		this._status = 'idle';
		this._locationId = null;
		this._locationName = null;
		this._locationPath = null;
		this._parentItemId = null;
		this._parentItemName = null;
		this._error = null;
		this._persistedCreatedAt = null; // Reset for next session
		this._persistedSessionId = null; // Reset for next session
		visionSession.serverRevision = null;
		this.latestDraft = null;
		this.pending = null;
		this.receipt = null;
		this.resumingAnalysis = false;
		this.acceptedPhotoIds.clear();
		this.photoIds = new WeakMap();
		this.serverRecovery = null;
		this.serverRecoveries = [];
		this.legacyRecovery = null;
		if (clearPersisted && scope) void this.persistQueue.then(() => sessionPersistence.clear(scope));
	}

	/** Drop in-memory work when changing collection while preserving the old scoped draft. */
	switchContext(): void {
		this.reset(false);
	}

	/** Start a new scan (keeps location and parent item if set) */
	startNew(): void {
		const locationId = this._locationId;
		const locationName = this._locationName;
		const locationPath = this._locationPath;
		const parentItemId = this._parentItemId;
		const parentItemName = this._parentItemName;
		const packingSession = this.packingSession;

		this.reset();

		if (locationId && locationName && locationPath) {
			this._locationId = locationId;
			this._locationName = locationName;
			this._locationPath = locationPath;
			this._parentItemId = parentItemId;
			this.packingSession = packingSession;
			this._parentItemName = parentItemName;
			this._status = 'capturing';
		} else {
			this._status = 'location';
		}
	}

	// =========================================================================
	// HELPERS
	// =========================================================================

	/** Clear error */
	clearError(): void {
		this._error = null;
	}

	/** Get source image for a review/confirmed item */
	getSourceImage(item: Pick<ReviewItem, 'sourceImageIndex'>): DeepReadonly<CapturedImage> | null {
		return this.captureService.getImage(item.sourceImageIndex);
	}

	/** Get last submission result (preserved after workflow completion) */
	get submissionResult(): DeepReadonly<SubmissionResult> | null {
		return this.submissionService.lastResult;
	}
}

// =============================================================================
// SINGLETON EXPORT
// =============================================================================

export const scanWorkflow = new ScanWorkflow();
