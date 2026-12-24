import { DOM_IDS } from '@utils/constants.js';

/**
 * Draws a product the assistant found as a card, for the results view.
 * @param {(productId: string, buttonElement: HTMLElement) => void} onProductAction - Called when the card's add button is clicked.
 * @param {(product: {id: string, image: string}) => void} onProductOpen - Called with the product when its card is clicked.
 * @returns {(product: Object) => HTMLElement} The `productSummary` data of an attachment in, its card out.
 */
export function createProductSummaryCard(onProductAction, onProductOpen) {
    return (product) => {
        const card = document.getElementById(DOM_IDS.PRODUCT_CARD_TEMPLATE).content.firstElementChild.cloneNode(true);
        const imageContainer = card.querySelector('.product-image');
        const imageValue = product.image || '🛒';
        if (typeof imageValue === 'string' && (imageValue.startsWith('/') || imageValue.startsWith('http'))) {
            imageContainer.textContent = '';
            const photo = document.createElement('img');
            photo.className = 'product-photo';
            photo.src = imageValue;
            photo.alt = product.name || '商品图片';
            photo.loading = 'lazy';
            imageContainer.appendChild(photo);
        } else {
            imageContainer.textContent = imageValue;
        }
        card.querySelector('.product-name').textContent = product.name;
        const shopperName = new URLSearchParams(window.location.search).get('name');
        const shopperQuery = shopperName ? `?${new URLSearchParams({ name: shopperName })}` : '';
        card.querySelector('.product-name').href = `/products/${encodeURIComponent(product.id)}${shopperQuery}`;
        card.querySelector('.product-card-rating').textContent = product.rating ? `⭐ ${product.rating}` : '';
        const price = card.querySelector('.price');
        const usesYuan = product.currency === 'CNY';
        price.value = product.price;
        price.textContent = `${usesYuan ? '¥' : '₹'}${product.price}`;
        price.title = `价格单位：${usesYuan ? '人民币（CNY）' : '印度卢比（INR）'}`;

        card.querySelector('.add-btn').addEventListener('click', async (event) => {
            await onProductAction?.(product.id, event.currentTarget);
        });

        // Clicking anywhere else on the card shows the product page
        card.addEventListener('click', (event) => {
            if (event.target.closest('button')) return;
            event.preventDefault();
            onProductOpen?.(product);
        });

        return card;
    };
}
