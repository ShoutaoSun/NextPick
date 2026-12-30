import { loadCart, updateCartQuantity, removeCartItem, clearCart, checkoutCart } from '@services/cart-service.js';

export class CartCount {
    /**
     * @param {string} [selector]
     * @param {(product: {id: string, image: string}) => void} [onOpenProduct]
     */
    constructor(selector = '.cart-count', onOpenProduct = null) {
        this.element = document.querySelector(selector);
        this.dialog = document.querySelector('.cart-dialog');
        this.onOpenProduct = onOpenProduct;
        document.querySelector('.cart-info').addEventListener('click', () => {
            this.dialog.showModal();
            this.load(this.userId);
        });
        this.dialog.addEventListener('click', (event) => {
            if (event.target === this.dialog) {
                this.dialog.close();
            }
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

    renderCart(content, cart) {
        const { items, summary, currency: code } = cart;
        if (!items.length) {
            const empty = document.createElement('div');
            empty.className = 'cart-empty';
            empty.textContent = '购物车还是空的，去挑选喜欢的商品吧。';
            content.replaceChildren(empty);
            return;
        }

        const currency = code === 'INR' ? '₹' : '¥';
        const list = document.createElement('ul');
        list.className = 'cart-items-list';

        for (const item of items) {
            const row = document.createElement('li');
            row.className = 'cart-item-row';

            const openDetail = () => {
                this.dialog.close();
                if (this.onOpenProduct) {
                    this.onOpenProduct({ id: item.productId, image: item.image || '' });
                } else {
                    window.location.href = `/products/${encodeURIComponent(item.productId)}`;
                }
            };

            const thumbBtn = document.createElement('button');
            thumbBtn.type = 'button';
            thumbBtn.className = 'cart-item-thumb';
            thumbBtn.setAttribute('aria-label', `查看 ${item.name} 详情`);
            const imgVal = item.image || '🛒';
            if (typeof imgVal === 'string' && (imgVal.startsWith('/') || imgVal.startsWith('http'))) {
                const img = document.createElement('img');
                img.src = imgVal;
                img.alt = item.name;
                thumbBtn.appendChild(img);
            } else {
                thumbBtn.textContent = imgVal;
            }
            thumbBtn.addEventListener('click', openDetail);

            const info = document.createElement('div');
            info.className = 'cart-item-info';

            const nameBtn = document.createElement('button');
            nameBtn.type = 'button';
            nameBtn.className = 'cart-item-name';
            nameBtn.textContent = item.name;
            nameBtn.title = '点击查看商品详情';
            nameBtn.addEventListener('click', openDetail);

            const unitPrice = document.createElement('span');
            unitPrice.className = 'cart-item-unit-price';
            const shopPrefix = item.shopName ? `${item.shopName} · ` : '';
            unitPrice.textContent = `${shopPrefix}单价 ${currency}${Number(item.salePrice).toFixed(2)}`;

            const controls = document.createElement('div');
            controls.className = 'cart-item-controls';

            const stepper = document.createElement('div');
            stepper.className = 'cart-stepper';

            const minusBtn = document.createElement('button');
            minusBtn.type = 'button';
            minusBtn.className = 'cart-step-btn';
            minusBtn.textContent = '−';
            minusBtn.setAttribute('aria-label', '减少数量');
            minusBtn.addEventListener('click', async () => {
                minusBtn.disabled = true;
                try {
                    const updated = await updateCartQuantity(this.userId, item.productId, item.quantity - 1);
                    this.update(updated.summary.totalItems);
                    this.renderCart(content, updated);
                } catch (error) {
                    console.error(error);
                    minusBtn.disabled = false;
                }
            });

            const qtySpan = document.createElement('span');
            qtySpan.className = 'cart-step-qty';
            qtySpan.textContent = String(item.quantity);

            const plusBtn = document.createElement('button');
            plusBtn.type = 'button';
            plusBtn.className = 'cart-step-btn';
            plusBtn.textContent = '＋';
            plusBtn.setAttribute('aria-label', '增加数量');
            plusBtn.addEventListener('click', async () => {
                plusBtn.disabled = true;
                try {
                    const updated = await updateCartQuantity(this.userId, item.productId, item.quantity + 1);
                    this.update(updated.summary.totalItems);
                    this.renderCart(content, updated);
                } catch (error) {
                    console.error(error);
                    plusBtn.disabled = false;
                }
            });

            stepper.append(minusBtn, qtySpan, plusBtn);

            const subtotal = document.createElement('strong');
            subtotal.className = 'cart-item-subtotal';
            subtotal.textContent = `${currency}${(item.salePrice * item.quantity).toFixed(2)}`;

            const removeBtn = document.createElement('button');
            removeBtn.type = 'button';
            removeBtn.className = 'cart-remove-btn';
            removeBtn.textContent = '删除';
            removeBtn.setAttribute('aria-label', `删除 ${item.name}`);
            removeBtn.addEventListener('click', async () => {
                removeBtn.disabled = true;
                try {
                    const updated = await removeCartItem(this.userId, item.productId);
                    this.update(updated.summary.totalItems);
                    this.renderCart(content, updated);
                } catch (error) {
                    console.error(error);
                    removeBtn.disabled = false;
                }
            });

            controls.append(stepper, subtotal, removeBtn);
            info.append(nameBtn, unitPrice, controls);
            row.append(thumbBtn, info);
            list.appendChild(row);
        }

        const footer = document.createElement('footer');
        footer.className = 'cart-footer';

        const clearBtn = document.createElement('button');
        clearBtn.type = 'button';
        clearBtn.className = 'cart-clear-btn';
        clearBtn.textContent = '清空购物车';
        clearBtn.addEventListener('click', async () => {
            if (!window.confirm('确定要清空购物车里的全部商品吗？')) return;
            clearBtn.disabled = true;
            try {
                await clearCart(this.userId);
                this.update(0);
                this.renderCart(content, { items: [], summary: { totalItems: 0, totalPrice: 0, totalDiscount: 0 }, currency: code });
            } catch (error) {
                console.error(error);
                clearBtn.disabled = false;
            }
        });

        const totalBox = document.createElement('div');
        totalBox.className = 'cart-total-box';

        const totalLine = document.createElement('div');
        totalLine.className = 'cart-total-line';
        totalLine.textContent = `共 ${summary.totalItems} 件 · 合计 `;

        const totalPrice = document.createElement('strong');
        totalPrice.className = 'cart-total-price';
        totalPrice.textContent = `${currency}${Number(summary.totalPrice).toFixed(2)}`;
        totalLine.appendChild(totalPrice);
        totalBox.appendChild(totalLine);

        if (summary.totalDiscount > 0.01) {
            const discountNote = document.createElement('span');
            discountNote.className = 'cart-discount-note';
            discountNote.textContent = `比最高价省 ${currency}${Number(summary.totalDiscount).toFixed(2)}`;
            totalBox.appendChild(discountNote);
        }

        const checkoutBtn = document.createElement('button');
        checkoutBtn.type = 'button';
        checkoutBtn.className = 'cart-checkout-btn';
        checkoutBtn.textContent = '提交订单';
        checkoutBtn.addEventListener('click', async () => {
            checkoutBtn.disabled = true;
            checkoutBtn.textContent = '锁定库存中…';
            try {
                const res = await checkoutCart(this.userId);
                this.update(0);
                const receipt = document.createElement('div');
                receipt.className = 'cart-checkout-receipt';
                const title = document.createElement('strong');
                title.textContent = `✅ 下单成功 · 订单号 ${res.orderId}`;
                const meta = document.createElement('p');
                const pathLabel = res.deductSource === 'redis_lua'
                    ? `Redis Lua 原子预扣 + ${res.mqBackend === 'kafka' ? 'Kafka' : '异步消息队列'} 落库 (${res.dbBackend})`
                    : `数据库乐观锁降级扣减 (${res.dbBackend})`;
                meta.textContent = `实付 ${currency}${Number(res.totalAmount).toFixed(2)} ｜ 扣减链路：${pathLabel}`;
                receipt.append(title, meta);
                content.replaceChildren(receipt);
            } catch (error) {
                console.error('Checkout failed:', error);
                checkoutBtn.disabled = false;
                checkoutBtn.textContent = '提交订单';
                window.alert(error.message || '下单失败，请稍后重试。');
            }
        });

        const footerActions = document.createElement('div');
        footerActions.className = 'cart-footer-actions';
        footerActions.append(totalBox, checkoutBtn);

        footer.append(clearBtn, footerActions);
        content.replaceChildren(list, footer);
    }
}
