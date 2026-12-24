import { fetchChatContext } from '@services/chat-service.js';
import { DOM_IDS } from '@utils/constants.js';

export class ContextPanel {
    /**
     * @param {() => {userId: string, sessionId: string}} getSession - Returns the current user and session.
     * @param {(sessionId: string) => void} onSessionSelect - Called when an earlier session is clicked.
     */
    constructor(getSession, onSessionSelect) {
        this.getSession = getSession;
        this.onSessionSelect = onSessionSelect;

        this.chatTab = document.getElementById(DOM_IDS.CHAT_TAB);
        this.contextTab = document.getElementById(DOM_IDS.CONTEXT_TAB);
        this.historyTab = document.getElementById(DOM_IDS.HISTORY_TAB);
        this.history = document.getElementById(DOM_IDS.HISTORY_PANEL);
        this.more = this.history.querySelector('.history-more');
        this.historyStatus = this.history.querySelector('[role="status"]');
        this.working = document.getElementById('context-working');
        this.preferences = document.getElementById(DOM_IDS.CONTEXT_PREFERENCES);
        this.summary = document.getElementById(DOM_IDS.CONTEXT_SUMMARY);
        this.sessions = document.getElementById(DOM_IDS.CONTEXT_SESSIONS);

        this.tabs = [this.chatTab, this.contextTab, this.historyTab];
        for (const tab of this.tabs) {
            tab.addEventListener('click', () => this.selectTab(tab));
        }
        this.more.addEventListener('click', () => this.loadPanel(this.historyTab, this.sessions.childElementCount));
    }

    showChat() {
        this.selectTab(this.chatTab);
    }

    selectTab(selected) {
        this.pending = null;
        for (const tab of this.tabs) {
            const active = tab === selected;
            tab.classList.toggle('active', active);
            if (active) tab.setAttribute('aria-current', 'true');
            else tab.removeAttribute('aria-current');
            document.getElementById(tab.getAttribute('aria-controls')).hidden = !active;
        }
        if (selected !== this.chatTab) this.loadPanel(selected);
    }

    async loadPanel(tab, offset = 0) {
        const { userId, sessionId } = this.getSession();
        const history = tab === this.historyTab;
        if (history) {
            if (!offset) this.sessions.replaceChildren();
            this.historyStatus.textContent = '正在加载…';
            this.more.hidden = true;
        }
        const request = fetchChatContext(userId, sessionId, offset);
        this.pending = request;
        try {
            const data = await request;
            if (request !== this.pending) return;
            if (history) {
                this.sessions.append(...data.sessions.map(session => this.createSessionItem(session, sessionId)));
                this.historyStatus.textContent = this.sessions.childElementCount ? '' : '还没有历史对话。';
                this.more.hidden = !data.hasMore;
                this.more.textContent = '加载更多';
            } else {
                this.renderMemory(data);
            }
        } catch (error) {
            if (request !== this.pending) return;
            if (history) {
                this.historyStatus.textContent = '历史记录加载失败。';
                this.more.textContent = '重试';
                this.more.hidden = false;
            } else {
                console.error('Error loading the context:', error);
            }
        }
    }

    renderMemory({ preferences, conversationSummary, task = {} }) {
        if (this.working) {
            const labels = [];
            if (task.maxPrice != null) labels.push(`预算上限：¥${task.maxPrice}`);
            if (task.category) labels.push(`品类限定：${task.category}`);
            if (task.minRating != null) labels.push(`最低评分：${task.minRating}★`);
            for (const term of task.excludeTerms || []) {
                labels.push(`排除：${term}`);
            }
            this.working.replaceChildren(...labels.map((label) => {
                const item = document.createElement('li');
                item.textContent = label;
                return item;
            }));
            this.working.nextElementSibling.hidden = labels.length > 0;
        }
        this.preferences.replaceChildren(...preferences.map((preference) => {
            const item = document.createElement('li');
            item.textContent = preference;
            return item;
        }));
        this.summary.textContent = conversationSummary || '';

        // Each list shows its empty message only when it has nothing to show
        this.preferences.nextElementSibling.hidden = preferences.length > 0;
        this.summary.nextElementSibling.hidden = Boolean(conversationSummary);
    }

    createSessionItem(session, currentSessionId) {
        const item = document.getElementById(DOM_IDS.CONTEXT_SESSION_TEMPLATE).content.firstElementChild.cloneNode(true);
        const button = item.querySelector('.context-session');

        item.querySelector('.context-session-title').textContent = session.title || '空白会话';
        if (session.startedAt) {
            const time = item.querySelector('.context-session-time');
            time.dateTime = session.startedAt;
            time.textContent = new Date(session.startedAt).toLocaleString('zh-CN', { dateStyle: 'medium', timeStyle: 'short' });
        }
        if (session.sessionId === currentSessionId) {
            button.classList.add('current');
            button.setAttribute('aria-current', 'true');
            item.querySelector('.context-session-time').prepend('当前对话 · ');
        }
        button.addEventListener('click', () => this.onSessionSelect(session.sessionId));

        return item;
    }
}
