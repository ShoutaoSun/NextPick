import { loadCart } from '@services/cart-service.js';

export class CartCount {
    constructor(selector = '.cart-count') {
        this.element = document.querySelector(selector);
        this.dialog = document.querySelector('.cart-dialog');
        document.querySelector('.cart-info').addEventListener('click', () => {
            this.dialog.showModal();
            this.load(this.userId);
        });
    }

    update(count) {
        if (this.element) {
            this.element.textContent = count || 0;
            this.element.classList.add('pulse');
            setTimeout(() => this.element.classList.remove('pulse'), 200);
        }
    }

    async load(userId) {
        this.userId = userId;
        const content = this.dialog.querySelector('.cart-content');
        content.textContent = '正在加载购物车…';
        try {
            const cart = await loadCart(userId);
            this.update(cart.summary.totalItems);
            if (this.dialog.open) this.renderCart(content, cart);
        } catch (error) {
            console.error('Failed to load cart:', error);
            content.textContent = '购物车加载失败，请稍后重新打开。';
        }
    }

    renderCart(content, { items, summary, currency: code }) {
        if (!items.length) {
            content.textContent = '购物车还是空的，去挑选喜欢的商品吧。';
            return;
        }

        const currency = code === 'CNY' ? '¥' : '₹';
        const list = document.createElement('ul');
        for (const item of items) {
            const row = document.createElement('li');
            const name = document.createElement('span');
            name.textContent = `${item.name} × ${item.quantity}`;
            const price = document.createElement('strong');
            price.textContent = currency + (item.salePrice * item.quantity).toFixed(2);
            row.append(name, price);
            list.append(row);
        }
        const total = document.createElement('p');
        total.textContent = `共 ${summary.totalItems} 件　合计 ${currency}${summary.totalPrice.toFixed(2)}`;
        content.replaceChildren(list, total);
    }
}
