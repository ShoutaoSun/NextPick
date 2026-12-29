export async function addToCart(userId, productId, quantity = 1, options = {}) {
    const { onLoad, onSuccess, onError } = options;

    try {
        onLoad?.();

        const res = await fetch('/api/cart/add', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                userId,
                productId,
                quantity
            }),
        });

        const result = await res.json();

        if (!result.success) {
            throw new Error(result.error || '加入购物车失败');
        }

        onSuccess?.(result);

    } catch (err) {
        console.error('Failed to add to cart:', err);
        const publicError = err instanceof TypeError || err instanceof SyntaxError
            ? new Error('无法连接购物车服务，请稍后重试。')
            : err;
        onError?.(publicError);
    }
}

export async function loadCart(userId) {
    const res = await fetch(`/api/cart/${encodeURIComponent(userId)}`);
    if (!res.ok) throw new Error('购物车加载失败');
    const cart = await res.json();
    if (!cart.success) throw new Error(cart.error || '购物车加载失败');
    return cart;
}

export async function updateCartQuantity(userId, productId, quantity) {
    const res = await fetch('/api/cart/update', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ userId, productId, quantity })
    });
    const result = await res.json();
    if (!res.ok || !result.success) {
        throw new Error(result.error || '更新数量失败');
    }
    return result.cartSummary;
}

export async function removeCartItem(userId, productId) {
    const res = await fetch(`/api/cart/${encodeURIComponent(userId)}/${encodeURIComponent(productId)}`, {
        method: 'DELETE'
    });
    const result = await res.json();
    if (!res.ok || !result.success) {
        throw new Error(result.error || '移除商品失败');
    }
    return result.cartSummary;
}

export async function clearCart(userId) {
    const res = await fetch(`/api/cart/${encodeURIComponent(userId)}`, {
        method: 'DELETE'
    });
    const result = await res.json();
    if (!res.ok || !result.success) {
        throw new Error(result.error || '清空购物车失败');
    }
    return result;
}
