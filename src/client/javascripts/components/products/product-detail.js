import { addToCart } from '@services/cart-service.js';
import { fetchProduct } from '@services/product-service.js';
import { ProductQuantity } from '@components/products/product-quantity.js';

/**
 * The details of a product, in the markup of the product_detail partial:
 * photo, Chinese taxonomy breadcrumb, dietary/allergen tags, SPU variant selector,
 * multi-merchant offer comparison list, quantity stepper, and Add to cart button.
 */
export class ProductDetail {
    constructor(userId, onAdded, onAddFailed) {
        this.root = document.querySelector('.product-detail');
        this.userId = userId;
        this.onAdded = onAdded;
        this.onAddFailed = onAddFailed;
        this.quantity = new ProductQuantity('quantity', 1, 10);
        this.selectedOffer = null;
        this.init();
    }

    init() {
        this.root.querySelectorAll('.quantity-btn').forEach((button) => {
            button.addEventListener('click', () => this.quantity.changeQuantity(parseInt(button.dataset.quantityChange)));
        });
        this.root.querySelector('.product-actions').addEventListener('submit', (event) => this.add(event));
    }

    fill(product, image) {
        this.root.querySelector('.product-info-section').dataset.productId = product.id;
        this.quantity.setQuantity(1);
        this.selectedOffer = null;

        const imageContainer = this.root.querySelector('.product-emoji');
        const imageValue = image || product.image || '🛒';
        if (typeof imageValue === 'string' && (imageValue.startsWith('/') || imageValue.startsWith('http'))) {
            imageContainer.textContent = '';
            const photo = document.createElement('img');
            photo.className = 'product-photo product-detail-photo';
            photo.src = imageValue;
            photo.alt = product.name || '商品图片';
            imageContainer.appendChild(photo);
        } else {
            imageContainer.textContent = imageValue;
        }

        const breadcrumb = this.root.querySelector('.product-breadcrumb');
        if (breadcrumb) {
            breadcrumb.textContent = product.taxonomyPath || '';
            breadcrumb.hidden = !product.taxonomyPath;
        }

        this.setText('.product-title', product.name);
        this.setText('.product-brand', product.brand ? `品牌：${product.brand}` : '');

        const hasChineseTaxonomy = Boolean(product.taxonomyPath);
        this.setText('.category-badge', product.category);
        this.setText('.subcategory-badge', product.subCategory);
        this.setText('.type-badge', product.type);
        this.root.querySelector('.product-badges').hidden = hasChineseTaxonomy;
        this.root.querySelector('.product-brand').hidden = !product.brand;
        this.root.querySelector('.subcategory-badge').hidden = !product.subCategory;
        this.root.querySelector('.type-badge').hidden = !product.type;

        this.renderTags(product);
        this.renderPricing(product);
        this.renderVariants(product);
        this.renderOffers(product);

        this.setText('.product-description p', product.description);
        this.root.querySelector('.product-description').hidden = !product.description;
    }

    renderTags(product) {
        const container = this.root.querySelector('.product-tags');
        if (!container) return;
        const dietary = product.dietaryTags || [];
        const allergens = product.allergens || [];
        container.textContent = '';
        container.hidden = dietary.length === 0 && allergens.length === 0;

        for (const tag of dietary) {
            const el = document.createElement('span');
            el.className = 'detail-tag detail-tag-dietary';
            el.textContent = tag;
            container.appendChild(el);
        }
        for (const item of allergens) {
            const el = document.createElement('span');
            el.className = 'detail-tag detail-tag-allergen';
            el.textContent = `含${item}`;
            container.appendChild(el);
        }
    }

    renderPricing(product, overridePrice = null) {
        const price = this.root.querySelector('.current-price');
        const oldPrice = this.root.querySelector('.detail-old-price');
        const range = this.root.querySelector('.detail-price-range');
        const usesYuan = product.currency === 'CNY';
        const symbol = usesYuan ? '¥' : '₹';
        const currencyName = usesYuan ? '人民币' : '印度卢比';
        const activePrice = overridePrice ?? product.salePrice;

        price.value = activePrice;
        price.textContent = `${symbol}${Number(activePrice).toFixed(2)}`;
        price.title = `价格单位：${currencyName}（${usesYuan ? 'CNY' : 'INR'}）`;
        this.root.querySelector('.product-pricing').setAttribute('aria-label', `价格信息，单位为${currencyName}`);

        if (oldPrice) {
            const showOld = product.marketPrice && product.marketPrice > activePrice;
            oldPrice.textContent = showOld ? `${symbol}${Number(product.marketPrice).toFixed(2)}` : '';
            oldPrice.hidden = !showOld;
        }
        const offers = product.offers || [];
        if (range) {
            if (offers.length > 1) {
                const minP = offers[0].priceCny;
                const maxP = offers[offers.length - 1].priceCny;
                range.textContent = `${offers.length} 家店铺在售 · ¥${Number(minP).toFixed(2)}～¥${Number(maxP).toFixed(2)}`;
                range.hidden = false;
            } else {
                range.hidden = true;
            }
        }
        this.root.querySelector('.sale-banner').hidden = !product.isOnSale;
    }

    renderVariants(product) {
        const section = this.root.querySelector('.product-variants');
        const list = this.root.querySelector('.variant-list');
        if (!section || !list) return;
        const variants = product.variants || [];
        list.textContent = '';
        if (variants.length <= 1) {
            section.hidden = true;
            return;
        }
        section.hidden = false;
        for (const variant of variants) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'variant-chip';
            if (variant.id === product.id) {
                btn.classList.add('active');
                btn.setAttribute('aria-current', 'true');
            }
            btn.textContent = `${variant.optionLabel} · ¥${Number(variant.salePrice).toFixed(2)}`;
            btn.addEventListener('click', async () => {
                if (variant.id === product.id) return;
                btn.disabled = true;
                try {
                    const nextProduct = await fetchProduct(variant.id);
                    this.fill(nextProduct, nextProduct.image);
                } catch (error) {
                    console.error('Switch variant failed:', error);
                    btn.disabled = false;
                }
            });
            list.appendChild(btn);
        }
    }

    renderOffers(product) {
        const section = this.root.querySelector('.product-offers');
        const list = this.root.querySelector('.offers-list');
        const count = this.root.querySelector('.offers-count');
        if (!section || !list) return;
        const offers = (product.offers || []).map((offer) => {
            const fee = Number(offer.shippingFeeCny || 0);
            const minOrd = Number(offer.minOrderCny || 0);
            const effShip = fee <= 0 || (minOrd > 0 && offer.priceCny >= minOrd) ? 0 : fee;
            return {
                ...offer,
                singleBuyTotalCny: offer.singleBuyTotalCny ?? Number((offer.priceCny + effShip).toFixed(2)),
            };
        });
        list.textContent = '';
        if (!offers.length) {
            section.hidden = true;
            return;
        }
        section.hidden = false;

        // Compute Pareto highlights: lowest raw unit price vs lowest single-buy delivered total
        const minRawPrice = Math.min(...offers.map((o) => o.priceCny));
        const minSingleBuy = Math.min(...offers.map((o) => o.singleBuyTotalCny));
        // Order by single-buy delivered total so the best immediate value sits first
        offers.sort((a, b) => a.singleBuyTotalCny - b.singleBuyTotalCny || a.priceCny - b.priceCny);

        if (count) {
            count.textContent = `共 ${product.offerCount || offers.length} 家在售（按单买到手价排序）`;
        }
        this.selectedOffer = offers[0];
        this.renderPricing(product, offers[0].priceCny);

        offers.forEach((offer, idx) => {
            const li = document.createElement('li');
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'offer-row';
            if (idx === 0) btn.classList.add('selected');

            const left = document.createElement('div');
            left.className = 'offer-shop';
            const shopName = document.createElement('span');
            shopName.className = 'offer-shop-name';
            shopName.textContent = offer.shopName;
            left.appendChild(shopName);

            const meta = document.createElement('div');
            meta.className = 'offer-meta';
            if (offer.singleBuyTotalCny <= minSingleBuy + 0.001) {
                const bestBuy = document.createElement('span');
                bestBuy.className = 'offer-badge offer-badge-best';
                bestBuy.textContent = '单买到手最省';
                meta.appendChild(bestBuy);
            }
            if (offer.priceCny <= minRawPrice + 0.001 && offer.singleBuyTotalCny > minSingleBuy + 0.001) {
                const rawLow = document.createElement('span');
                rawLow.className = 'offer-badge offer-badge-bundle';
                rawLow.textContent = '裸价最低 · 凑单省';
                meta.appendChild(rawLow);
            }
            if (offer.promoTag) {
                const promo = document.createElement('span');
                promo.className = 'offer-badge offer-badge-promo';
                promo.textContent = offer.promoTag;
                meta.appendChild(promo);
            }
            const ship = document.createElement('span');
            ship.className = 'offer-shipping';
            if (offer.shippingFeeCny > 0 && offer.minOrderCny > 0) {
                ship.textContent = `运费¥${offer.shippingFeeCny}（满¥${offer.minOrderCny}免）`;
            } else if (offer.shippingFeeCny > 0) {
                ship.textContent = `运费¥${offer.shippingFeeCny}`;
            } else {
                ship.textContent = '免运费';
            }
            meta.appendChild(ship);

            if (typeof offer.stock === 'number') {
                const stockEl = document.createElement('span');
                stockEl.className = offer.stock <= 15 ? 'offer-stock offer-stock-low' : 'offer-stock';
                stockEl.textContent = offer.stock <= 0 ? '已售罄' : (offer.stock <= 15 ? `仅剩 ${offer.stock} 件` : `库存 ${offer.stock} 件`);
                meta.appendChild(stockEl);
            }
            left.appendChild(meta);

            const priceBox = document.createElement('div');
            priceBox.className = 'offer-price-box';
            const priceEl = document.createElement('span');
            priceEl.className = 'offer-price';
            priceEl.textContent = `¥${Number(offer.priceCny).toFixed(2)}`;
            priceBox.appendChild(priceEl);

            if (offer.singleBuyTotalCny > offer.priceCny + 0.001) {
                const totalEl = document.createElement('span');
                totalEl.className = 'offer-delivered-total';
                totalEl.textContent = `单买含运 ¥${Number(offer.singleBuyTotalCny).toFixed(2)}`;
                priceBox.appendChild(totalEl);
            } else {
                const totalEl = document.createElement('span');
                totalEl.className = 'offer-delivered-total offer-delivered-free';
                totalEl.textContent = '免运直达';
                priceBox.appendChild(totalEl);
            }

            btn.appendChild(left);
            btn.appendChild(priceBox);
            btn.addEventListener('click', () => {
                list.querySelectorAll('.offer-row').forEach((row) => row.classList.remove('selected'));
                btn.classList.add('selected');
                this.selectedOffer = offer;
                this.renderPricing(product, offer.priceCny);
            });

            li.appendChild(btn);
            list.appendChild(li);
        });
    }

    setText(selector, text) {
        const el = this.root.querySelector(selector);
        if (el) el.textContent = text ?? '';
    }

    async add(event) {
        event.preventDefault();

        const button = this.root.querySelector('.add-to-cart-btn');
        const icon = button.querySelector('i');
        const label = button.querySelector('.add-to-cart-label');
        const originalIconClass = icon.className;
        const originalLabel = label.textContent;

        button.disabled = true;
        icon.className = 'fas fa-spinner fa-spin';
        label.textContent = '正在添加…';

        await addToCart(this.userId, this.root.querySelector('.product-info-section').dataset.productId, this.quantity.getQuantity(), {
            shopId: this.selectedOffer?.shopId || null,
            shopName: this.selectedOffer?.shopName || null,
            unitPrice: this.selectedOffer?.priceCny ?? null,
            onSuccess: (result) => {
                icon.className = '';
                label.textContent = '✅ 已添加';
                this.onAdded(result);
            },
            onError: (error) => {
                icon.className = '';
                label.textContent = '❌ 添加失败';
                this.onAddFailed(error);
            }
        });

        setTimeout(() => {
            button.disabled = false;
            icon.className = originalIconClass;
            label.textContent = originalLabel;
        }, 2000);
    }
}
