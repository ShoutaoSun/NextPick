/**
 * Gets the details of one product.
 * @param {string} productId
 * @returns {Promise<{id: string, name: string, category: string, brand?: string, salePrice: number, rating: number, description?: string}>}
 */
export async function fetchProduct(productId) {
    const res = await fetch(`/api/products/${encodeURIComponent(productId)}`);
    const result = await res.json();

    if (!res.ok || !result.success) {
        throw new Error(result.error || '加载商品失败');
    }

    return result.product;
}

/**
 * Fetches curated shelf products for the home storefront, optionally filtered by category.
 * @param {string} [category]
 * @param {number} [limit]
 * @returns {Promise<Array<Object>>}
 */
export async function fetchFeaturedProducts(category = '', limit = 16) {
    const params = new URLSearchParams({ limit: String(limit) });
    if (category) {
        params.set('category', category);
    }
    const res = await fetch(`/api/products/featured?${params.toString()}`);
    const result = await res.json();

    if (!res.ok || !result.success) {
        throw new Error(result.error || '加载商品列表失败');
    }

    return result.products || [];
}
