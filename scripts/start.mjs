import 'dotenv/config';
import { spawn } from 'node:child_process';
import { existsSync, mkdirSync } from 'node:fs';
import net from 'node:net';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const children = [];
let closing = false;

function stop(code = 0) {
    if (closing) {
        return;
    }
    closing = true;
    for (const child of children) {
        child.kill('SIGTERM');
    }
    process.exitCode = code;
}

function start(label, executable, arguments_) {
    const child = spawn(executable, arguments_, {
        cwd: root,
        stdio: 'inherit',
        env: { ...process.env, PYTHONUNBUFFERED: '1' },
    });
    children.push(child);
    child.on('error', () => {
        console.error(`${label}启动失败，请检查依赖和可执行文件路径。`);
        stop(1);
    });
    child.on('exit', (code) => {
        if (!closing) {
            console.error(`${label}已退出。`);
            stop(code || 1);
        }
    });
    return child;
}

function portIsOpen(host, port) {
    return new Promise((resolve) => {
        const socket = net.createConnection({ host, port });
        socket.setTimeout(1000);
        socket.once('connect', () => { socket.destroy(); resolve(true); });
        socket.once('error', () => { socket.destroy(); resolve(false); });
        socket.once('timeout', () => { socket.destroy(); resolve(false); });
    });
}

async function waitUntil(check, label) {
    for (let attempt = 0; attempt < 80 && !closing; attempt++) {
        if (await check()) {
            return;
        }
        await new Promise((resolve) => setTimeout(resolve, 250));
    }
    throw new Error(`${label}未就绪，请查看上方启动日志。`);
}

try {
    const python = process.env.PYTHON_EXECUTABLE || path.join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
    if (!existsSync(python)) {
        throw new Error('请先创建 .venv 并安装 python/requirements.txt 中的依赖，步骤见 README。');
    }

    const redis = new URL(process.env.REDIS_URL || 'redis://127.0.0.1:6379/0');
    const redisPort = Number(redis.port || 6379);
    if (!(await portIsOpen(redis.hostname, redisPort))) {
        if (!['localhost', '127.0.0.1', '::1'].includes(redis.hostname)) {
            throw new Error('无法连接已配置的 Redis 服务，请检查 REDIS_URL。');
        }
        const directory = path.join(root, '.local-data/redis');
        mkdirSync(directory, { recursive: true });
        start('Redis', process.env.REDIS_SERVER_PATH || 'redis-server', [
            '--bind', redis.hostname, '--port', String(redisPort),
            '--dir', directory, '--appendonly', 'yes', '--save', '',
        ]);
        await waitUntil(() => portIsOpen(redis.hostname, redisPort), 'Redis');
    }

    const pythonPort = process.env.PYTHON_PORT || '8000';
    const apiUrl = process.env.PYTHON_API_URL || `http://127.0.0.1:${pythonPort}`;
    process.env.PYTHON_API_URL = apiUrl;
    start('Python 后端', python, ['-m', 'uvicorn', 'nextpick.api:app', '--app-dir', 'python', '--host', '127.0.0.1', '--port', pythonPort]);
    await waitUntil(async () => {
        try {
            return (await fetch(`${apiUrl}/health`, { signal: AbortSignal.timeout(1000) })).ok;
        } catch {
            return false;
        }
    }, 'Python 后端');

    start('前端页面服务', process.execPath, ['src/index.ts']);
    console.info(`购物助手：http://localhost:${process.env.SERVER_PORT || '3000'}（Ctrl+C 停止）`);
} catch (error) {
    console.error(error.message);
    stop(1);
}

process.on('SIGINT', () => stop());
process.on('SIGTERM', () => stop());
