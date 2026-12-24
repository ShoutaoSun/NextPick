"""Unified three-tier catalog schema (SPU -> SKU -> Offer) and image manifest."""

from typing import Literal

from pydantic import BaseModel, Field


TaxonomySource = Literal["shopsimulator", "extended_grocery"]
CatalogSource = Literal["shopsimulator", "openfoodfacts", "gov_price", "synthetic"]
ImageKind = Literal[
    "product_exact",
    "spu_fallback",
    "matched_product",
    "category_representative",
]
VerifiedStatus = Literal["verified", "auto_cleaned", "needs_review"]
OfferChannel = Literal[
    "supermarket",
    "wet_market",
    "flagship",
    "self_operated",
    "fresh_warehouse",
    "discount_store",
]
OfferKind = Literal["real_gov_median", "real_shopsimulator", "calibrated_offer"]


class TaxonomyPath(BaseModel):
    """ShopSimulator-compatible category path with explicit source provenance."""

    domain_zh: str = Field(min_length=1)
    levels: list[str] = Field(min_length=1, max_length=4)
    full_path: str = Field(min_length=1)
    taxonomy_source: TaxonomySource = "shopsimulator"

    @classmethod
    def from_levels(
        cls,
        domain_zh: str,
        levels: list[str],
        taxonomy_source: TaxonomySource = "shopsimulator",
    ) -> "TaxonomyPath":
        cleaned = [part.strip() for part in levels if part and part.strip()]
        return cls(
            domain_zh=domain_zh.strip(),
            levels=cleaned,
            full_path="›".join(cleaned),
            taxonomy_source=taxonomy_source,
        )


class PackSize(BaseModel):
    """Normalized net content aligned with align_catalog.size_of."""

    each: str
    unit: str
    count: int = Field(default=1, ge=1)
    total: str


class NutritionInfo(BaseModel):
    """Per-100g/100ml nutrition facts for hard-constraint filtering."""

    energy_kcal_100g: float | None = Field(default=None, ge=0)
    protein_g_100g: float | None = Field(default=None, ge=0)
    fat_g_100g: float | None = Field(default=None, ge=0)
    carbs_g_100g: float | None = Field(default=None, ge=0)
    sugars_g_100g: float | None = Field(default=None, ge=0)
    sodium_mg_100g: float | None = Field(default=None, ge=0)


class SpuRecord(BaseModel):
    """Parent product entity shared across flavor/pack SKU variants."""

    spu_id: str = Field(min_length=1)
    source: CatalogSource
    source_id: str = Field(min_length=1)
    brand: str = ""
    title: str = Field(min_length=1)
    taxonomy: TaxonomyPath
    description: str = ""
    main_image_url: str | None = None


class SkuRecord(BaseModel):
    """Sellable SKU unit (target: 5,000 - 10,000 unique SKUs)."""

    sku_id: str = Field(min_length=1)
    spu_id: str = Field(min_length=1)
    source: CatalogSource
    source_sku_id: str = Field(min_length=1)
    barcode: str | None = None
    title: str = Field(min_length=1)
    option_label: str = ""
    brand: str = ""
    taxonomy: TaxonomyPath
    size: PackSize | None = None
    ingredients_text: str = ""
    allergens: list[str] = Field(default_factory=list)
    dietary_tags: list[str] = Field(default_factory=list)
    nutrition: NutritionInfo | None = None
    image_path: str | None = None
    image_url: str | None = None
    image_kind: ImageKind | None = None
    is_synthetic: bool = False
    verified_status: VerifiedStatus = "auto_cleaned"


class OfferRecord(BaseModel):
    """Merchant/store offer bound to a SKU (target: ~30,000 offers)."""

    offer_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    shop_id: str = Field(min_length=1)
    shop_name: str = Field(min_length=1)
    channel: OfferChannel
    city: str = ""
    price_cny: float = Field(gt=0)
    original_price_cny: float | None = Field(default=None, gt=0)
    unit_price_cny: float | None = Field(default=None, gt=0)
    min_order_cny: float = Field(default=0.0, ge=0)
    shipping_fee_cny: float = Field(default=0.0, ge=0)
    promo_tag: str | None = None
    in_stock: bool = True
    offer_kind: OfferKind
    observation_dates: list[str] = Field(default_factory=list)
    source_url: str | None = None


class ImageManifestRecord(BaseModel):
    """Auditable local image cache entry with provenance and hash."""

    sku_id: str = Field(min_length=1)
    image_kind: ImageKind
    local_path: str = Field(min_length=1)
    source_url: str = ""
    license: str = Field(min_length=1)
    sha256: str = Field(min_length=1)
    width: int | None = Field(default=None, ge=1)
    height: int | None = Field(default=None, ge=1)
    status: Literal["ok", "missing", "failed"] = "ok"
