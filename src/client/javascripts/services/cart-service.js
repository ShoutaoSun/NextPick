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

export async function loadCartCount(userId, options = {}) {
    const { onLoad, onSuccess, onError } = options;

    try {
        onLoad?.();

        const res = await fetch(`/api/cart/${userId}`);

        if (!res.ok) {
            onSuccess?.({ success: true, summary: { totalItems: 0 } });
            return;
        }

        const cart = await res.json();
        onSuccess?.(cart);

    } catch (err) {
        console.error('Failed to load cart count:', err);
        onError?.(err);
    }
}
