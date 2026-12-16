import { Router } from 'express';
import { requestPython } from '../../../lib/python-api.ts';
import CONFIG from '#config';
import { HttpStatusCode } from '#lib/errors';

const router = Router();

/* GET product details page (HTML view) */
router.get('/:productId', async function(req, res, next) {
	const { productId } = req.params;
	
	try {
		const upstream = await requestPython(`/api/products/${encodeURIComponent(productId)}`);
		if (!upstream.ok && upstream.status !== 404) {
			throw new Error('商品服务暂时不可用');
		}
		const result = await upstream.json();
		const product = result.product;
		
		if (!product) {
			return res.status(HttpStatusCode.NOT_FOUND).render('error', { 
				message: '未找到该商品',
				error: { status: HttpStatusCode.NOT_FOUND }
			});
		}

		res.render('product', { 
			appName: CONFIG.appName || 'NextPick',
			product: product,
			productImage: product.image || '🛒'
		});
	} catch (error) {
		console.error('Error loading product page:', error);
		res.status(HttpStatusCode.INTERNAL_SERVER_ERROR).render('error', {
				message: '商品加载失败，请稍后重试',
			error: { status: HttpStatusCode.INTERNAL_SERVER_ERROR }
		});
	}
});

export default router;

