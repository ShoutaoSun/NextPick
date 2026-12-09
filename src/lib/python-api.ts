import type { Request, Response, NextFunction } from 'express';
import CONFIG from '../config.ts';

// The browser keeps its original same-origin API. Python owns the business logic.
export function requestPython(path: string, options?: RequestInit) {
    return fetch(new URL(path, CONFIG.pythonApiUrl), options);
}

export async function proxyPythonApi(request: Request, response: Response, next: NextFunction) {
    const controller = new AbortController();
    response.on('close', () => controller.abort());

    try {
        const upstream = await requestPython(request.originalUrl, {
            method: request.method,
            headers: { 'Content-Type': 'application/json', Accept: request.get('Accept') || '*/*' },
            body: ['GET', 'HEAD'].includes(request.method) ? undefined : JSON.stringify(request.body),
            signal: controller.signal,
        });

        response.status(upstream.status);
        for (const name of ['content-type', 'cache-control', 'x-accel-buffering']) {
            const value = upstream.headers.get(name);
            if (value) {
                response.setHeader(name, value);
            }
        }

        if (upstream.headers.get('content-type')?.includes('text/event-stream')) {
            response.flushHeaders();
        }

        // Forward chunks as they arrive so tokens and product cards remain streamed.
        if (upstream.body) {
            for await (const chunk of upstream.body) {
                if (response.destroyed) {
                    break;
                }
                response.write(chunk);
            }
        }
        response.end();
    } catch (error) {
        if (controller.signal.aborted) {
            return;
        }
        if (response.headersSent) {
            response.write(`event: error\ndata: ${JSON.stringify({ message: 'Python 服务连接中断，请稍后重试。' })}\n\n`);
            response.end();
        } else {
            response.status(503).json({ success: false, error: '暂时无法连接 Python 服务，请确认后端已启动。' });
        }
    }
}
