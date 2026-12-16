import { request } from './client';
import type { ServerDraft } from './drafts';
import { createUuidV4 } from '$lib/utils/uuid';

export interface PhotoReceipt {
	photo_id: string;
	status: 'pending' | 'verified' | 'rejected' | 'uncertain' | 'retry_requested';
	attempt?: string;
	candidates?: string[];
}
export interface SaveRow {
	entity_id: string | null;
	status: 'pending' | 'uncertain' | 'incomplete' | 'saved';
	attempt?: string;
	photos?: PhotoReceipt[];
	primary?: 'pending' | 'checking' | 'verified';
}
export interface Candidate {
	id: string;
	name: string;
	quantity: number;
	created_at?: string;
	fingerprint: string;
}
export interface Confirmation {
	revision: number;
	operation_id: string;
	items: { name: string }[];
	photos?: { photo_id: string; derived?: string }[][];
}
export interface Receipt extends Confirmation {
	complete: boolean;
	rows: SaveRow[];
}
function selected(photo_id: string, reference?: string) {
	if (!reference) return { photo_id };
	if (!/^draft-derived:[a-f0-9]{64}$/.test(reference))
		throw new Error('Save the edited photo before confirming.');
	return { photo_id, derived: reference.slice('draft-derived:'.length) };
}
export function confirmation(draft: ServerDraft): Confirmation {
	const { confirmedItems, parentItemId, locationId } = draft.state;
	if (!confirmedItems?.length) throw new Error('Save the item details before confirming.');
	const items = confirmedItems.map((item) => ({
		name: item.name,
		quantity: item.quantity,
		description: item.description,
		tag_ids: item.tag_ids,
		parent_id: parentItemId,
		location_id: locationId,
		manufacturer: item.manufacturer,
		model_number: item.model_number,
		serial_number: item.serial_number,
		purchase_price: item.purchase_price,
		purchase_from: item.purchase_from,
		notes: item.notes,
		asset_id: item.asset_id,
		custom_fields: item.custom_fields,
		schema_revision: item.schema_revision,
		category_id: item.category_id,
	}));
	const photos = confirmedItems.map((item) => {
		const result = (item.additionalPhotoIds ?? []).map((id, i) =>
			selected(id, item.compressedAdditionalDataUrls?.[i])
		);
		if (item.originalPhotoId)
			result.unshift(
				selected(item.originalPhotoId, item.customThumbnail || item.compressedDataUrl)
			);
		else if (item.customThumbnail || item.compressedDataUrl)
			throw new Error('Review the primary photo before submitting.');
		return result;
	});
	return { revision: draft.revision, operation_id: createUuidV4(), items, photos };
}
export function confirmationData(receipt: Receipt): Confirmation {
	const { revision, operation_id, items, photos } = receipt;
	return { revision, operation_id, items, photos };
}
export const saves = {
	read: (id: string) => request<Receipt>(`/drafts/${id}/save`),
	submit: (id: string, body: Confirmation) =>
		request<Receipt>(`/drafts/${id}/save`, {
			method: 'POST',
			body: JSON.stringify(body),
			timeout: 180000,
		}),
	candidates: (id: string, index: number) =>
		request<Candidate[]>(`/drafts/${id}/save/${index}/candidates`),
	resolve: (id: string, index: number, decision: Record<string, unknown>, photo?: string) =>
		request<Receipt>(`/drafts/${id}/save/${index}${photo ? '/photos/' + photo : ''}/resolve`, {
			method: 'POST',
			body: JSON.stringify(decision),
			timeout: 180000,
		}),
};
