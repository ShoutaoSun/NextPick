import { fetchChatContext, deleteSession, clearAllSessions, deleteMentalState } from '@services/chat-service.js';
import { DOM_IDS } from '@utils/constants.js';

const ACTION_LABELS = {
    ADD: '新增',
    REINFORCE: '强化',
    SUPERSEDE: '覆盖演化',
    CONTRADICT: '已取消',
    DELETE: '已删除',
};

export class ContextPanel {
    /**
     * @param {() => {userId: string, sessionId: string}} getSession - Returns the current user and session.
     * @param {(sessionId: string) => void} onSessionSelect - Called when an earlier session is clicked.
     * @param {(deletedSessionId: string | null) => void} [onSessionDeleted] - Called after deleting one session or clearing all (null).
     */
    constructor(getSession, onSessionSelect, onSessionDeleted = null) {
        this.getSession = getSession;
        this.onSessionSelect = onSessionSelect;
        this.onSessionDeleted = onSessionDeleted;

        this.chatTab = document.getElementById(DOM_IDS.CHAT_TAB);
        this.contextTab = document.getElementById(DOM_IDS.CONTEXT_TAB);
        this.historyTab = document.getElementById(DOM_IDS.HISTORY_TAB);
        this.history = document.getElementById(DOM_IDS.HISTORY_PANEL);
        this.more = this.history.querySelector('.history-more');
        this.clearAllBtn = document.getElementById('clear-all-history');
        this.historyStatus = this.history.querySelector('[role="status"]');
        this.workingMind = document.getElementById('context-working-mind');
        this.working = document.getElementById('context-working');
        this.mindStates = document.getElementById('context-mind-states');
        this.preferences = document.getElementById(DOM_IDS.CONTEXT_PREFERENCES);
        this.evolution = document.getElementById('context-evolution');
        this.summary = document.getElementById(DOM_IDS.CONTEXT_SUMMARY);
        this.sessions = document.getElementById(DOM_IDS.CONTEXT_SESSIONS);

        this.tabs = [this.chatTab, this.contextTab, this.historyTab];
        for (const tab of this.tabs) {
            tab.addEventListener('click', () => this.selectTab(tab));
        }
        this.more.addEventListener('click', () => this.loadPanel(this.historyTab, this.sessions.childElementCount));
        if (this.clearAllBtn) {
            this.clearAllBtn.addEventListener('click', () => this.handleClearAll());
        }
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
                const hasItems = this.sessions.childElementCount > 0;
                this.historyStatus.textContent = hasItems ? '' : '还没有历史对话。';
                this.more.hidden = !data.hasMore;
                this.more.textContent = '加载更多';
                if (this.clearAllBtn) this.clearAllBtn.hidden = !hasItems;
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

    renderMemory({ preferences = [], conversationSummary, task = {}, mindMemory = null }) {
        // 1. Working Mind (current situated reasoning: situation, active vs suspended, proactive intention)
        if (this.workingMind) {
            const wm = mindMemory?.workingMind;
            this.workingMind.replaceChildren();
            if (wm) {
                const header = document.createElement('div');
                header.className = 'mind-card-header';
                const sitBadge = document.createElement('span');
                sitBadge.className = 'mind-situation-badge';
                sitBadge.textContent = `情境：${wm.situationLabel || '日常自用'}`;
                const pathBadge = document.createElement('span');
                pathBadge.className = 'mind-path-badge';
                pathBadge.textContent = wm.reasoningPath === 'hybrid_llm' ? 'LLM 深度推理' : '本地快速心智';
                header.append(sitBadge, pathBadge);
                this.workingMind.append(header);

                const activeStates = wm.activeStates || [];
                const suspendedStates = wm.suspendedStates || [];
                if (activeStates.length || suspendedStates.length) {
                    const tagRow = document.createElement('div');
                    tagRow.className = 'mind-tag-row';
                    for (const st of activeStates) {
                        const chip = document.createElement('span');
                        chip.className = 'mind-tag mind-tag-active';
                        chip.textContent = `生效 · ${st.value}`;
                        tagRow.append(chip);
                    }
                    for (const st of suspendedStates) {
                        const chip = document.createElement('span');
                        chip.className = 'mind-tag mind-tag-suspended';
                        chip.title = st.reason || '';
                        chip.textContent = `暂挂起 · ${st.value}`;
                        tagRow.append(chip);
                    }
                    this.workingMind.append(tagRow);
                }

                if (suspendedStates.length) {
                    const reasonNote = document.createElement('p');
                    reasonNote.className = 'mind-suspend-note';
                    reasonNote.textContent = suspendedStates[0].reason;
                    this.workingMind.append(reasonNote);
                }

                const dirs = wm.retrievalDirectives || {};
                const dirParts = [];
                if (dirs.hardExcludeTerms?.length) dirParts.push(`硬过滤：${dirs.hardExcludeTerms.join('、')}`);
                if (dirs.boostDietaryTags?.length) dirParts.push(`饮食加权：${dirs.boostDietaryTags.join('、')}`);
                if (dirs.boostBrands?.length) dirParts.push(`品牌加权：${dirs.boostBrands.join('、')}`);
                if (dirs.demoteBrands?.length) dirParts.push(`品牌降权：${dirs.demoteBrands.join('、')}`);
                if (dirs.softBudgetAnchor != null) dirParts.push(`心理价位：¥${dirs.softBudgetAnchor}`);
                if (dirParts.length) {
                    const dirLine = document.createElement('p');
                    dirLine.className = 'mind-directive-line';
                    dirLine.textContent = `搜推联动 · ${dirParts.join(' ｜ ')}`;
                    this.workingMind.append(dirLine);
                }

                if (wm.proactiveIntention) {
                    const intentLine = document.createElement('p');
                    intentLine.className = 'mind-intention-line';
                    intentLine.textContent = wm.proactiveIntention;
                    this.workingMind.append(intentLine);
                }
            }
            this.workingMind.nextElementSibling.hidden = Boolean(wm);
        }

        // 2. Active working task constraints
        if (this.working) {
            const labels = [];
            if (task.maxPrice != null) labels.push(`预算上限：¥${task.maxPrice}`);
            if (task.category) labels.push(`品类限定：${task.category}`);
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

        // 3. Structured Multi-Family Mental States (+ fallback to legacy flat preferences)
        const activeNodes = mindMemory?.activeStates || [];
        if (this.mindStates) {
            this.mindStates.replaceChildren();
            const groups = new Map();
            for (const node of activeNodes) {
                const key = node.familyLabel || node.family;
                if (!groups.has(key)) groups.set(key, []);
                groups.get(key).push(node);
            }
            for (const [familyLabel, items] of groups.entries()) {
                const groupEl = document.createElement('div');
                groupEl.className = 'mind-family-group';
                const titleEl = document.createElement('div');
                titleEl.className = 'mind-family-title';
                titleEl.textContent = familyLabel;
                groupEl.append(titleEl);

                for (const st of items) {
                    groupEl.append(this.createMentalStateCard(st));
                }
                this.mindStates.append(groupEl);
            }
        }

        const unmatchedLegacy = preferences.filter(p => !activeNodes.some(n => n.value.includes(p) || p.includes(n.value)));
        this.preferences.replaceChildren(...unmatchedLegacy.map((preference) => {
            const item = document.createElement('li');
            item.textContent = preference;
            return item;
        }));
        const hasAnyLongTerm = activeNodes.length > 0 || unmatchedLegacy.length > 0;
        this.preferences.nextElementSibling.hidden = hasAnyLongTerm;

        // 4. Evolution Audit Log
        const evoLog = mindMemory?.evolutionLog || [];
        if (this.evolution) {
            this.evolution.replaceChildren(...evoLog.map((ev) => {
                const li = document.createElement('li');
                li.className = 'mind-evo-item';
                const badge = document.createElement('span');
                badge.className = `mind-evo-badge mind-evo-${(ev.action || 'add').toLowerCase()}`;
                badge.textContent = ACTION_LABELS[ev.action] || ev.action;
                const text = document.createElement('span');
                text.className = 'mind-evo-text';
                if (ev.action === 'SUPERSEDE' && ev.old_value && ev.new_value) {
                    text.textContent = `${ev.old_value} → ${ev.new_value}`;
                } else {
                    text.textContent = ev.new_value || ev.old_value || ev.reason || '';
                }
                li.append(badge, text);
                return li;
            }));
        }
        this.summary.textContent = conversationSummary || '';
        this.summary.nextElementSibling.hidden = evoLog.length > 0 || Boolean(conversationSummary);
    }

    createMentalStateCard(state) {
        const card = document.createElement('div');
        card.className = `mind-state-card mind-family-${state.family}`;

        const top = document.createElement('div');
        top.className = 'mind-state-top';
        const val = document.createElement('span');
        val.className = 'mind-state-value';
        val.textContent = state.value;

        const delBtn = document.createElement('button');
        delBtn.type = 'button';
        delBtn.className = 'mind-state-delete';
        delBtn.setAttribute('aria-label', '删除此心智状态');
        delBtn.textContent = '×';
        delBtn.addEventListener('click', async () => {
            const { userId } = this.getSession();
            try {
                await deleteMentalState(userId, state.stateId);
                await this.loadPanel(this.contextTab);
            } catch (error) {
                console.error('Delete mental state failed:', error);
            }
        });
        top.append(val, delBtn);
        card.append(top);

        const meta = document.createElement('div');
        meta.className = 'mind-state-meta';
        const srcBadge = document.createElement('span');
        srcBadge.className = state.sourceType === 'implicit_behavior' ? 'mind-src-implicit' : 'mind-src-explicit';
        srcBadge.textContent = state.sourceType === 'implicit_behavior' ? '加购行为印证' : '对话声明';
        const conf = document.createElement('span');
        conf.className = 'mind-conf-text';
        conf.textContent = `置信度 ${Math.round((state.effectiveWeight ?? state.confidence) * 100)}%${state.reinforceCount > 1 ? ` · 印证×${state.reinforceCount}` : ''}`;
        meta.append(srcBadge, conf);
        card.append(meta);

        if (state.supersedesValue) {
            const evo = document.createElement('div');
            evo.className = 'mind-state-supersede';
            evo.textContent = `演化替代：原「${state.supersedesValue}」`;
            card.append(evo);
        }
        if (state.evidenceQuotes?.length) {
            const quote = document.createElement('div');
            quote.className = 'mind-state-evidence';
            quote.textContent = `溯源：“${state.evidenceQuotes[state.evidenceQuotes.length - 1]}”`;
            card.append(quote);
        }
        return card;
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

        const deleteBtn = item.querySelector('.context-session-delete');
        if (deleteBtn) {
            deleteBtn.addEventListener('click', async (event) => {
                event.stopPropagation();
                await this.handleDeleteOne(session.sessionId, item);
            });
        }

        return item;
    }

    async handleDeleteOne(sessionId, rowElement) {
        const { userId } = this.getSession();
        try {
            await deleteSession(userId, sessionId);
            rowElement.remove();
            const hasItems = this.sessions.childElementCount > 0;
            this.historyStatus.textContent = hasItems ? '' : '还没有历史对话。';
            if (this.clearAllBtn) this.clearAllBtn.hidden = !hasItems;
            this.onSessionDeleted?.(sessionId);
        } catch (error) {
            console.error('Delete session failed:', error);
            this.historyStatus.textContent = '删除失败，请稍后重试。';
        }
    }

    async handleClearAll() {
        if (!window.confirm('确定要清空全部历史对话记录吗？此操作无法撤销。')) return;
        const { userId } = this.getSession();
        try {
            await clearAllSessions(userId);
            this.sessions.replaceChildren();
            this.historyStatus.textContent = '还没有历史对话。';
            this.more.hidden = true;
            if (this.clearAllBtn) this.clearAllBtn.hidden = true;
            this.onSessionDeleted?.(null);
        } catch (error) {
            console.error('Clear sessions failed:', error);
            this.historyStatus.textContent = '清空失败，请稍后重试。';
        }
    }
}
