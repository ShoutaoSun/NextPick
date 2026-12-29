export let CHATS = {}; // In-memory store of sessionId → messages

/**
 * @typedef {Object} ChatMessage
 * @property {'user' | 'assistant'} role - Who sent the message.
 * @property {string} content - The actual message text.
 * @property {boolean} [isCached] - Whether the message came from cache.
 * @property {number|string} [responseTime] - Response time (optional).
 * @property {Object} [usage] - Token usage for this response (input, output, total and detail counts).
 * @property {string[]} [suggestedFollowUps] - Short messages the shopper could send next, shown as buttons under the response.
 * @property {Array<{type: 'productSummary', data: {id: string, name: string, price: number, image: string}}>} [attachments] - Content that comes with this response for the UI to render, mostly structured data.
 */

export const chatData = {
    get chats() {
        return CHATS;
    },
    set chats(newChats) {
        CHATS = newChats;
    },

    /**
     * Adds a message to the conversation stored under a session ID.
     * @param {string} sessionId - The ID of the session.
     * @param {ChatMessage} message - The message to add.
     */
    addMessage(sessionId, message) {
        CHATS[sessionId] = CHATS[sessionId] || [];
        CHATS[sessionId].push(message);
    },

    /**
     * Returns the preview text of the first message in a conversation.
     * @param {string} sessionId 
     * @param {number} length 
     * @returns {string}
     */
    getPreview(sessionId, length = 25) {
        const firstMessage = CHATS[sessionId]?.[0]?.content || '';
        return firstMessage.length > 0 ? firstMessage.slice(0, length) + '...' : '';
    }
};

// The health endpoint checks Python and Redis without asking the model for a reply.
export async function isBackendOnline() {
    try {
        const response = await fetch('/api/health', {
            cache: 'no-store',
            signal: AbortSignal.timeout(5000)
        });
        if (!response.ok) return false;
        const health = await response.json();
        return health.status === 'ok' && health.redis === 'connected';
    } catch {
        return false;
    }
}

async function getJson(url) {
    const res = await fetch(url);
    if (!res.ok) {
        const error = await res.json();
        throw new Error(error.error || '请求失败，请稍后重试。');
    }
    return res.json();
}

/**
 * Gets what the assistant knows about the shopper: saved preferences, the summary of the
 * current session, and the latest earlier sessions.
 * @param {string} userId
 * @param {string} sessionId - The current session.
 * @param {number} [offset] - Earlier conversations to skip.
 * @returns {Promise<{hasMore: boolean, preferences: string[], conversationSummary: string|null, sessions: Array<{sessionId: string, title: string, startedAt?: string}>}>}
 */
export function fetchChatContext(userId, sessionId, offset = 0) {
    return getJson(`/api/ai/chat/context?${new URLSearchParams({ userId, sessionId, offset })}`);
}

/**
 * Gets the messages of one of the shopper's earlier sessions.
 * @param {string} sessionId
 * @returns {Promise<{messages: Array<{role: string, content: string, createdAt?: string, attachments?: Array}>, summary: string|null}>}
 */
export function fetchSessionMessages(sessionId) {
    return getJson(`/api/ai/chat/sessions/${encodeURIComponent(sessionId)}`);
}

/**
 * Deletes a single saved session from history.
 * @param {string} userId
 * @param {string} sessionId
 */
export async function deleteSession(userId, sessionId) {
    const res = await fetch(`/api/ai/chat/sessions/${encodeURIComponent(sessionId)}?${new URLSearchParams({ userId })}`, {
        method: 'DELETE'
    });
    if (!res.ok) {
        throw new Error('删除历史记录失败');
    }
    return res.json();
}

/**
 * Clears all saved history sessions for the current user.
 * @param {string} userId
 */
export async function clearAllSessions(userId) {
    const res = await fetch(`/api/ai/chat/sessions?${new URLSearchParams({ userId })}`, {
        method: 'DELETE'
    });
    if (!res.ok) {
        throw new Error('清空历史记录失败');
    }
    return res.json();
}

/**
 * Removes one active working-memory constraint from the current session task.
 * @param {string} sessionId
 * @param {string} field - 'maxPrice' | 'category' | 'excludeTerm'
 * @param {string} [value]
 */
export async function removeTaskConstraint(sessionId, field, value = '') {
    const params = new URLSearchParams({ field });
    if (value) params.set('value', value);
    const res = await fetch(`/api/ai/chat/task/${encodeURIComponent(sessionId)}?${params.toString()}`, {
        method: 'DELETE'
    });
    if (!res.ok) {
        throw new Error('移除条件失败');
    }
    return res.json();
}

/**
 * Deletes a single persisted ShopMindMem mental state node for the current user.
 * @param {string} userId
 * @param {string} stateId
 */
export async function deleteMentalState(userId, stateId) {
    const res = await fetch(`/api/ai/chat/memory/${encodeURIComponent(stateId)}?${new URLSearchParams({ userId })}`, {
        method: 'DELETE'
    });
    if (!res.ok) {
        throw new Error('删除心智状态失败');
    }
    return res.json();
}

/**
 * Reads the server's stream of events and returns the last one, which carries the full reply.
 * What the assistant is doing, the reply's text and its attachments arrive first, as they are ready.
 * @param {Response} res
 * @param {(text: string) => void} [onToken]
 * @param {(step: {key: string, label: string, status: 'started'|'finished', durationMs?: number}) => void} [onStep]
 * @param {(attachments: Array) => void} [onAttachments] - called with the attachments, which arrive before the reply is complete
 * @returns {Promise<{content: string, attachments?: Array, suggestedFollowUps?: string[], usage?: Object, isCachedResponse: boolean}>}
 */
async function readReply(res, onToken, onStep, onAttachments) {
    const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
    let unread = '';
    let reply = null;

    for (;;) {
        const { value, done } = await reader.read();
        if (done) break;

        // Each event is "event: <type>" and "data: <json>", followed by a blank line
        unread += value;
        const events = unread.split('\n\n');
        unread = events.pop();

        for (const event of events) {
            const [typeLine, dataLine] = event.split('\n');
            const type = typeLine.slice('event: '.length);
            const data = JSON.parse(dataLine.slice('data: '.length));

            if (type === 'token') {
                onToken?.(data.text);
            } else if (type === 'step') {
                onStep?.(data);
            } else if (type === 'attachments') {
                onAttachments?.(data.attachments);
            } else if (type === 'done') {
                reply = data;
            } else if (type === 'error') {
                throw new Error(data.message);
            }
        }
    }

    if (!reply) throw new Error('回复未完成，请稍后重试。');
    return reply;
}

/**
 * Sends a chat message to the server.
 * 
 * @param {string} userId 
 * @param {string} sessionId 
 * @param {string} message 
 * @param {Object} [options]
 * @param {() => void} [options.onLoad]                 - called before fetch
 * @param {(text: string) => void} [options.onToken]    - called with each piece of the reply as it is written
 * @param {(step: {key: string, label: string, status: 'started'|'finished', durationMs?: number}) => void} [options.onStep] - called when a step starts and finishes
 * @param {(attachments: Array) => void} [options.onAttachments] - called with the attachments as soon as they are ready, before the reply is complete
 * @param {(reply: string) => void} [options.onSuccess] - called with assistant reply
 * @param {(error: any) => void} [options.onError]      - called on fetch or server error
 * @param {boolean} [options.lookupSimilarResponses]      - whether to look up similar responses in the semantic cache (default: true)
 */
export async function sendChatMessage(userId, sessionId, message, options = {}) {
    const { onLoad, onToken, onStep, onAttachments, onSuccess, onError, lookupSimilarResponses = true } = options;

    try {
        onLoad?.();
        const startTime = performance.now();
        const res = await fetch('/api/ai/chat', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                userId,
                sessionId,
                message,
                lookupSimilarResponses
            })
        });

        if (!res.ok) {
            const error = await res.json();
            throw new Error(error.error || '请求失败，请稍后重试。');
        }

        const data = await readReply(res, onToken, onStep, onAttachments);

        const endTime = performance.now();
        const responseTime = (endTime - startTime) / 1000; // in seconds

        const chatMessageObject = {
            role: 'assistant',
            content: data.content,
            isCachedResponse: data.isCachedResponse,
            usage: data.usage,
            attachments: data.attachments,
            suggestedFollowUps: data.suggestedFollowUps,
            task: data.task || {},
            responseTime
        }
        chatData.addMessage(sessionId, chatMessageObject);
        
        onSuccess?.(chatMessageObject);

    } catch (error) {
        const publicError = error instanceof TypeError || error instanceof SyntaxError
            ? new Error('无法连接购物服务或读取回复，请检查服务是否已启动。')
            : error;
        onError?.(publicError);
    }
}

