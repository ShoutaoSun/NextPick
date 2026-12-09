import { Router } from 'express';
import CONFIG from '#config';

const router = Router();

/* GET home page - directly serve the chat interface */
router.get('/', function (req, res, next) {
	res.render('home-page', { appName: CONFIG.appName || 'NextPick' });
});

router.get('/app', function (req, res, next) {
	res.render('home-page', { appName: CONFIG.appName || 'NextPick' });
});

export default router;
