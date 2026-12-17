"""Vision tool API routes."""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from loguru import logger

from homebox_companion import (
    analyze_item_details_from_images,
    detect_items_from_bytes,
    encode_compressed_image_to_base64,
    encode_image_bytes_to_data_uri,
)
from homebox_companion import (
    correct_item as llm_correct_item,
)
from homebox_companion.ai import vision_budget
from homebox_companion.ai.images import INVALID_IMAGE_MESSAGE, validate_image_bytes
from homebox_companion.core import inventory_suggestions
from homebox_companion.tools.vision.models import get_custom_fields_dict

from ...dependencies import (
    VisionContext,
    get_verified_gateway,
    get_vision_context,
    require_vision_ready,
    validate_file_size,
)
from ...schemas.vision import (
    AdvancedItemDetails,
    CompressedImage,
    CorrectedItemResponse,
    CorrectionResponse,
    DetectedItemResponse,
    DetectionResponse,
    DuplicateMatchResponse,
)
from ...services.duplicate_checker import DuplicateChecker
from ...services.image_processing import decode_heif, is_heif, run_image_processing
from ...vision_runtime import CancelRequest

router = APIRouter()


@router.get("/usage")
async def usage(draft_id: UUID | None = None, gateway=Depends(get_verified_gateway)):
    """Show the current user's API calls. Limits apply to the server."""
    from homebox_companion.ai import vision_budget
    from homebox_companion.ai.vision_profiles import resolve_vision_profile

    profile = resolve_vision_profile()
    return await asyncio.to_thread(
        vision_budget.report,
        gateway.access.identity_scope,
        profile.model if profile.backend == "litellm" else None,
        str(draft_id) if draft_id else None,
    )


@router.post("/cancel")
async def cancel_analysis(request: Request, body: CancelRequest, gateway=Depends(get_verified_gateway)):
    from ..inventory_schema import homebox

    group = await homebox(gateway, "/groups")
    active = getattr(request.app.state, "vision_active", None)
    if (
        active is None
        or active.scope is None
        or active.owner != gateway.access.identity_scope
        or not isinstance(group, dict)
        or group.get("id") != str(active.scope.collection_id)
        or (gateway.access.group_id and gateway.access.group_id != group.get("id"))
        or active.request_id != body.request_id
        or active.scope.draft_id != body.draft_id
        or active.scope.analysis_revision != body.analysis_revision
    ):
        return {"cancelled": False}
    active.cancelled.set()
    return {"cancelled": True}


def _vision_input(contents: bytes) -> tuple[bytes, str]:
    if is_heif(contents):
        return decode_heif(contents, preview=True), "image/jpeg"
    return contents, validate_image_bytes(contents)


async def _validated_image(file: UploadFile, request: Request) -> tuple[bytes, str]:
    return await _decode(await validate_file_size(file, request.app.state.settings))


async def _decode(contents: bytes) -> tuple[bytes, str]:
    card = vision_budget.card.get()
    if card and card.recovery:
        card.recovery.originals.append(hashlib.sha256(contents).hexdigest())
    try:
        return await run_image_processing(_vision_input, contents)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=INVALID_IMAGE_MESSAGE) from exc


def filter_default_tag(tag_ids: list[str] | None, default_tag_id: str | None) -> list[str]:
    """Filter out the default tag from AI-suggested tags.

    The frontend auto-adds the default tag, so we remove it from AI suggestions
    to avoid the AI duplicating what the frontend will add anyway.

    Args:
        tag_ids: List of tag IDs suggested by the AI.
        default_tag_id: The default tag ID to filter out.

    Returns:
        Filtered list of tag IDs.
    """
    if not tag_ids:
        return []
    if not default_tag_id:
        return tag_ids
    return [tid for tid in tag_ids if tid != default_tag_id]


def _check_views(items, *, single=False):
    """Stop inconsistent suggestions before the editor can accept any fields."""
    messages = {
        "different_item": "These photos may show different items. Remove the unrelated photo and check the item.",
        "conflict": "The labels disagree. Check the original photos and select the correct label.",
        "label_only": "Add an overview of the item to this label before analysis.",
    }
    for item in items:
        if item.view_issue:
            raise HTTPException(422, messages[item.view_issue])
    if single and len(items) > 1:
        raise HTTPException(422, "You selected one item. Check the photos or choose separate items.")


@router.post("/detect", response_model=DetectionResponse)
async def detect_items(
    request: Request,
    image: Annotated[UploadFile, File(description="Primary image file to analyze")],
    ctx: Annotated[VisionContext, Depends(get_vision_context)],
    _vision_ready: Annotated[None, Depends(require_vision_ready)],
    single_item: Annotated[bool, Form()] = False,
    extra_instructions: Annotated[str | None, Form()] = None,
    extract_extended_fields: Annotated[bool, Form()] = True,
    additional_images: Annotated[
        list[UploadFile] | None, File(description="Additional images for the same item")
    ] = None,
) -> DetectionResponse:
    """Analyze an uploaded image and detect items using LLM vision.

    Args:
        image: The primary image file to analyze.
        ctx: Vision context with auth token, tags, and preferences.
        _vision_ready: The selected vision backend is ready.
        single_item: If True, treat everything as a single item.
        extra_instructions: Optional user hint about what's in the image.
        extract_extended_fields: If True, also extract extended fields.
        additional_images: Optional additional images for the same item(s).
    """
    additional_count = len(additional_images) if additional_images else 0
    logger.info(f"Detecting items from image: {image.filename} (+ {additional_count} additional)")
    logger.info(f"Single item mode: {single_item}, Extra instructions: {extra_instructions}")
    logger.info(f"Extract extended fields: {extract_extended_fields}")

    # Read and validate primary image
    original = await validate_file_size(image, request.app.state.settings)
    checksum = hashlib.sha256(original).hexdigest()
    image_bytes, content_type = await _decode(original)
    del original
    logger.debug(f"Primary image size: {len(image_bytes)} bytes")

    # Read additional images if provided (with size validation)
    additional_image_data: list[tuple[bytes, str]] = []
    if additional_images:
        for add_img in additional_images:
            add_bytes, add_mime = await _validated_image(add_img, request)
            additional_image_data.append((add_bytes, add_mime))
            logger.debug(f"Additional image: {add_img.filename}, size: {len(add_bytes)} bytes")

    if photo_id := request.headers.get("X-Companion-Photo-ID"):
        from homebox_companion.ai.worker_client import current_call

        from ...services import draft_store
        from ...vision_runtime import canonical_uuid
        from ..drafts import storage_call, verified_scope

        call = current_call.get()
        if call is None or call.scope is None:
            raise HTTPException(409, "Check the selected vision profile")
        identity = await verified_scope(request, ctx.gateway)
        try:
            call.job_action = await storage_call(
                draft_store.register_job,
                str(call.scope.draft_id),
                identity.key,
                str(canonical_uuid(photo_id)),
                checksum,
                call.scope.analysis_revision,
                str(call.request_id),
                call.profile_revision,
            )
        except KeyError as error:
            raise HTTPException(404, "Draft photo not found") from error
        except FileExistsError as error:
            raise HTTPException(409, "Check the current analysis") from error

    logger.debug(f"Loaded {len(ctx.tags)} tags for context")

    # Get image quality settings
    max_dimension, jpeg_quality = request.app.state.settings.image_quality_params

    # Run AI detection and image compression in parallel
    async def compress_all_images() -> list[CompressedImage]:
        """Compress all images (primary + additional) for Homebox upload in parallel."""
        all_images_to_compress = [(image_bytes, content_type)] + additional_image_data

        async def compress_one(img_bytes: bytes, _mime: str) -> CompressedImage:
            """Compress a single image with concurrency limiting."""
            base64_data, mime = await run_image_processing(
                encode_compressed_image_to_base64, img_bytes, max_dimension, jpeg_quality
            )
            return CompressedImage(data=base64_data, mime_type=mime)

        # Compress all images in parallel
        return await asyncio.gather(*[compress_one(img_bytes, mime) for img_bytes, mime in all_images_to_compress])

    # Detect items
    logger.info("Starting LLM vision detection and image compression...")

    # Run detection and compression in parallel
    detection_task = detect_items_from_bytes(
        image_bytes=image_bytes,
        mime_type=content_type,
        tags=ctx.tags,
        single_item=single_item,
        extra_instructions=extra_instructions,
        extract_extended_fields=extract_extended_fields,
        additional_images=additional_image_data,
        field_preferences=ctx.field_preferences,
        output_language=ctx.output_language,
        custom_fields=ctx.custom_fields,
        inventory_context=inventory_suggestions.context(ctx.inventory),
    )
    compression_task = compress_all_images()

    detected, compressed_images = await asyncio.gather(detection_task, compression_task)

    logger.info(f"Detected {len(detected)} items, compressed {len(compressed_images)} images")

    if ctx.inventory:
        _check_views(detected, single=single_item)

    # Build response items first
    response_items = [
        DetectedItemResponse(
            name=item.name,
            quantity=item.quantity,
            description=item.description,
            tag_ids=filter_default_tag(item.tag_ids, ctx.default_tag_id),
            manufacturer=item.manufacturer,
            model_number=item.model_number,
            serial_number=item.serial_number,
            purchase_price=item.purchase_price,
            purchase_from=item.purchase_from,
            notes=item.notes,
            custom_fields=get_custom_fields_dict(item, ctx.custom_fields),
            inventory_suggestion=inventory_suggestions.checked(ctx.inventory, item.inventory_suggestion),
        )
        for item in detected
    ]

    # ==========================================================================
    # DUPLICATE DETECTION: Check items with serial numbers for existing matches
    # ==========================================================================
    items_with_serials = [item for item in response_items if item.serial_number]
    if items_with_serials:
        logger.info(f"Checking {len(items_with_serials)} item(s) with serial numbers for duplicates")
        checker = DuplicateChecker(ctx.gateway)

        async def check_one(item: DetectedItemResponse) -> None:
            """Check a single item for duplicates and attach match if found."""
            try:
                assert item.serial_number is not None
                match = await checker.check_serial_number(item.serial_number)
                if match:
                    item.duplicate_match = DuplicateMatchResponse(
                        item_id=match.item_id,
                        item_name=match.item_name,
                        serial_number=match.serial_number,
                        location_name=match.location_name,
                    )
                    logger.info(
                        f"Duplicate found for '{item.name}': matches '{match.item_name}' "
                        f"(serial: {match.serial_number})"
                    )
            except Exception as e:
                logger.warning(f"Duplicate check failed for serial '{item.serial_number}': {e}")

        await asyncio.gather(*[check_one(item) for item in items_with_serials])

    return DetectionResponse(
        items=response_items,
        compressed_images=compressed_images,
    )


@router.post("/analyze", response_model=AdvancedItemDetails)
async def analyze_item_advanced(
    request: Request,
    images: Annotated[list[UploadFile], File(description="Images to analyze")],
    item_name: Annotated[str, Form()],
    ctx: Annotated[VisionContext, Depends(get_vision_context)],
    _vision_ready: Annotated[None, Depends(require_vision_ready)],
    item_description: Annotated[str | None, Form()] = None,
) -> AdvancedItemDetails:
    """Analyze multiple images to extract detailed item information."""
    logger.info(f"Advanced analysis for item: {item_name}")
    logger.debug(f"Description: {item_description}")
    logger.debug(f"Number of images: {len(images) if images else 0}")

    if not images:
        logger.warning("No images provided for analysis")
        raise HTTPException(status_code=400, detail="At least one image is required")

    # Validate and convert images to data URIs
    validated_images = [await _validated_image(image, request) for image in images]
    image_data_uris = [
        encode_image_bytes_to_data_uri(img_bytes, mime_type) for img_bytes, mime_type in validated_images
    ]

    # Analyze images
    logger.info(f"Analyzing {len(image_data_uris)} images with LLM...")
    details = await analyze_item_details_from_images(
        image_data_uris=image_data_uris,
        item_name=item_name,
        item_description=item_description,
        tags=ctx.tags,
        field_preferences=ctx.field_preferences,
        output_language=ctx.output_language,
        custom_fields=ctx.custom_fields,
        inventory_context=inventory_suggestions.context(ctx.inventory),
    )
    if ctx.inventory:
        _check_views([details])
    logger.info("Analysis complete")

    # Filter out default tag from AI suggestions (frontend will auto-add it)
    return AdvancedItemDetails(
        name=details.name,
        description=details.description,
        serial_number=details.serial_number,
        model_number=details.model_number,
        manufacturer=details.manufacturer,
        purchase_price=details.purchase_price,
        notes=details.notes,
        tag_ids=filter_default_tag(details.tag_ids, ctx.default_tag_id),
        custom_fields=get_custom_fields_dict(details, ctx.custom_fields),
        inventory_suggestion=inventory_suggestions.checked(ctx.inventory, details.inventory_suggestion),
    )


# Maximum length for correction instructions to prevent abuse
MAX_CORRECTION_INSTRUCTIONS_LENGTH = 2000


@router.post("/correct", response_model=CorrectionResponse)
async def correct_item(
    request: Request,
    image: Annotated[UploadFile, File(description="Original image of the item")],
    current_item: Annotated[str, Form(description="JSON string of current item")],
    correction_instructions: Annotated[str, Form(description="User's correction feedback")],
    ctx: Annotated[VisionContext, Depends(get_vision_context)],
    _vision_ready: Annotated[None, Depends(require_vision_ready)],
) -> CorrectionResponse:
    """Correct an item based on user feedback.

    This endpoint allows users to provide feedback about a detected item,
    and the AI will re-analyze with the feedback.
    """
    logger.info("Item correction request received")

    # Validate correction instructions
    if not correction_instructions or not correction_instructions.strip():
        raise HTTPException(status_code=400, detail="Correction instructions are required")

    if len(correction_instructions) > MAX_CORRECTION_INSTRUCTIONS_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Correction instructions too long. Maximum {MAX_CORRECTION_INSTRUCTIONS_LENGTH} characters allowed."
            ),
        )

    # Sanitize - strip and truncate for safety
    correction_instructions = correction_instructions.strip()[:MAX_CORRECTION_INSTRUCTIONS_LENGTH]
    preview = correction_instructions[:100]
    logger.debug(f"Correction instructions ({len(correction_instructions)} chars): {preview}...")

    # Parse current item from JSON string
    try:
        current_item_dict = json.loads(current_item)
    except json.JSONDecodeError as e:
        logger.exception("Invalid JSON for current_item")
        raise HTTPException(status_code=400, detail="Invalid current_item JSON") from e

    logger.debug(f"Current item: {current_item_dict}")

    # Read and validate image size
    image_bytes, content_type = await _validated_image(image, request)
    image_data_uri = encode_image_bytes_to_data_uri(image_bytes, content_type)

    logger.debug(f"Loaded {len(ctx.tags)} tags for context")

    # Call the correction function
    logger.info("Starting LLM item correction...")
    corrected_items = await llm_correct_item(
        image_data_uri=image_data_uri,
        current_item=current_item_dict,
        correction_instructions=correction_instructions,
        tags=ctx.tags,
        field_preferences=ctx.field_preferences,
        output_language=ctx.output_language,
        custom_fields=ctx.custom_fields,
        inventory_context=inventory_suggestions.context(ctx.inventory),
    )
    if ctx.inventory:
        _check_views(corrected_items)
    logger.info(f"Correction resulted in {len(corrected_items)} item(s)")

    # Filter out default tag from AI suggestions (frontend will auto-add it)
    return CorrectionResponse(
        items=[
            CorrectedItemResponse(
                name=item.name,
                quantity=item.quantity,
                description=item.description,
                tag_ids=filter_default_tag(item.tag_ids, ctx.default_tag_id),
                manufacturer=item.manufacturer,
                model_number=item.model_number,
                serial_number=item.serial_number,
                purchase_price=item.purchase_price,
                purchase_from=item.purchase_from,
                notes=item.notes,
                custom_fields=get_custom_fields_dict(item, ctx.custom_fields),
                inventory_suggestion=inventory_suggestions.checked(ctx.inventory, item.inventory_suggestion),
            )
            for item in corrected_items
        ],
        message=f"Corrected to {len(corrected_items)} item(s)",
    )
