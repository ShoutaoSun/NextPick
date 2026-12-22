import { sendChatMessage, fetchSessionMessages, isBackendOnline } from '@services/chat-service.js';
import { DOM_IDS, CSS_SELECTORS } from '@utils/constants.js';

import { ChatWindow } from '@components/chat/chat-window/chat-window.js';
import { ChatInput } from '@components/chat/chat-input/chat-input.js';
import { ContextPanel } from '@components/chat/context-panel/context-panel.js';
import { SuggestionButtons } from '@components/chat/chat-input/suggestion-buttons.js';

import { CartCount } from '@components/cart/cart-count.js';
import { CartButton } from '@components/cart/cart-button.js';

import { SearchBar } from '@components/search/search-bar.js';
import { ProductCard } from '@components/products/product-card.js';
import { ProductDetail } from '@components/products/product-detail.js';
import { ProductView } from '@components/products/product-view.js';
import { ResultsView } from '@components/results/results-view.js';
import { createProductSummaryCard } from '@components/products/product-summary-card.js';
import { NotificationSystem } from '@components/notifications/notification-system.js';
import { SessionManager } from '@components/session/session-manager.js';

export class ShoppingApp {
    constructor() {
        this.isLoading = false;
        this.init();
    }

    init() {
        this.status = document.querySelector('.assistant-info .status');
        this.checkConnection = this.checkConnection.bind(this);
        document.addEventListener('visibilitychange', this.checkConnection);
        window.addEventListener('online', this.checkConnection);
        window.addEventListener('offline', this.checkConnection);
        this.checkConnection();

        this.sessionManager = new SessionManager(
            (session) => this.handleNewChat(session)
        );

        const session = this.sessionManager.initializeSession();
        this.userId = session.userId;
        this.sessionId = session.sessionId;

        this.cartCount = new CartCount(CSS_SELECTORS.CART_COUNT);
        this.cartCount.load(this.userId);
        this.cartButton = new CartButton(
            (result) => this.handleCartSuccess(result),
            (error) => this.handleCartError(error)
        );

        this.productView = new ProductView(
            DOM_IDS.CANVAS,
            DOM_IDS.CLOSE_PRODUCT_VIEW,
            new ProductDetail(
                this.userId,
                (result) => this.handleCartSuccess(result),
                (error) => this.handleCartError(error)
            )
        );

        this.resultsView = new ResultsView(
            {
                productSummary: createProductSummaryCard(
                    (productId, buttonElement) => this.handleProductAction(productId, buttonElement),
                    (product) => this.productView.open(product)
                )
            },
            (messageElement) => this.chatWindow.scrollToMessage(messageElement)
        );

        this.chatWindow = new ChatWindow(DOM_IDS.CHAT_MESSAGES);

        this.contextPanel = new ContextPanel(
            () => ({ userId: this.userId, sessionId: this.sessionId }),
            (sessionId) => this.loadSession(sessionId)
        );

        this.chatInput = new ChatInput(
            DOM_IDS.CHAT_FORM,
            DOM_IDS.CHAT_INPUT,
            (message) => this.sendMessage(message)
        );

        this.suggestionButtons = new SuggestionButtons(DOM_IDS.CHAT_MESSAGES, (text) => {
            this.chatInput.setValue(text);
            this.sendMessage(text);
        });

        this.searchBar = new SearchBar(
            CSS_SELECTORS.SEARCH_BAR,
            CSS_SELECTORS.MAIN_SEARCH,
            (query) => this.handleMainSearch(query)
        );

        this.productCard = new ProductCard(
            (productName, categoryName) => this.handleProductCardAction(productName, categoryName)
        );
    }

    async checkConnection() {
        clearTimeout(this.healthTimer);
        if (document.hidden) {
            this.latestCheck = null;
            return;
        }

        const check = isBackendOnline();
        this.latestCheck = check;
        const online = await check;
        // A newer check may have started while this request was pending.
        if (check !== this.latestCheck) return;
        if (this.status.dataset.online !== String(online)) {
            this.status.dataset.online = String(online);
            this.status.textContent = online ? '在线' : '连接中断，正在重试';
        }
        this.healthTimer = setTimeout(this.checkConnection, online ? 15000 : 5000);
    }

    async sendMessage(message) {
        if (this.isLoading) return;

        this.isLoading = true;
        document.getElementById('new-chat').disabled = true;
        this.chatWindow.clearSuggestedFollowUps();
        this.chatWindow.addMessage(message, 'user');
        this.chatWindow.showTypingIndicator();

        const lookupSimilarResponses = document.getElementById(DOM_IDS.LOOKUP_SIMILAR_RESPONSES_TOGGLE)?.checked ?? true;

        // The cards come before the reply is finished, so they are not added again when it is
        let cardsShown = false;

        await sendChatMessage(this.userId, this.sessionId, message, {
            lookupSimilarResponses,
            onStep: (step) => this.chatWindow.showTask(step),
            onToken: (text) => {
                this.chatWindow.appendToReply(text);
            },
            onAttachments: (attachments) => {
                cardsShown = this.resultsView.add(message, attachments);
            },
            onSuccess: (chatMessage) => {
                this.chatWindow.hideTypingIndicator();
                const messageElement = this.chatWindow.addMessage(chatMessage.content, 'assistant', chatMessage);
                if (cardsShown) {
                    this.resultsView.linkMessage(messageElement);
                } else {
                    this.resultsView.add(message, chatMessage.attachments, messageElement);
                }
                this.chatWindow.showSuggestedFollowUps(chatMessage.suggestedFollowUps);

                this.cartCount.load(this.userId);
            },
            onError: (error) => {
                console.error('Error sending message:', error);
                this.checkConnection();
                this.chatWindow.hideTypingIndicator();
                this.chatWindow.addMessage(error.message, 'assistant');
            }
        });

        this.isLoading = false;
        document.getElementById('new-chat').disabled = false;
    }

    async handleProductAction(productId, buttonElement) {
        await this.cartButton.addToCartFromChat(this.userId, productId, buttonElement);
    }

    handleCartSuccess(result) {
        NotificationSystem.success(`${result.message}`);
        this.cartCount.update(result.cartSummary.summary.totalItems);
    }

    handleCartError(error) {
        NotificationSystem.error('加入购物车失败，请稍后重试。');
    }

    async loadSession(sessionId) {
        if (this.isLoading) {
            NotificationSystem.error('请等当前回复完成后再切换对话。');
            return;
        }
        if (sessionId !== this.sessionId) {
            const previous = this.sessionId;
            try {
                const { messages } = await fetchSessionMessages(sessionId);

                if (this.sessionId !== previous || this.isLoading || this.contextPanel.history.hidden) return;
                if (!messages.length) throw new Error('该对话已不存在');
                this.chatInput.setValue('');
                this.sessionManager.switchSession(sessionId);
                this.sessionId = sessionId;

                this.chatWindow.clear();
                this.resultsView.clear();

                // The cards of an earlier answer are shown in the canvas, as they were when the answer came
                let question = '';
                messages.forEach((message) => {
                    if (message.role === 'user') {
                        question = message.content;
                        this.chatWindow.addMessage(message.content, 'user', message);
                    } else {
                        const messageElement = this.chatWindow.addMessage(message.content, 'assistant', message);
                        this.resultsView.add(question, message.attachments, messageElement);
                    }
                });
            } catch (error) {
                console.error('Error loading the session:', error);
                NotificationSystem.error('无法加载该会话，请稍后重试。');
                return;
            }
        }

        this.contextPanel.showChat();
    }

    handleNewChat(session) {
        this.userId = session.userId;
        this.sessionId = session.sessionId;
        this.chatWindow.clear();
        this.chatInput.setValue('');
        this.chatWindow.showNewChatMessage();
        this.resultsView.clear();
        this.contextPanel.showChat();
        this.chatInput.focus();
    }

    handleMainSearch(query) {
        this.chatInput.setValue(`帮我找${query}`);
        this.sendMessage(`帮我找${query}`);
    }

    handleProductCardAction(productName, categoryName) {
        if (categoryName) {
            this.chatInput.setValue(`帮我找${categoryName}类商品`);
            this.chatInput.focus();
        } else if (productName) {
            this.sendMessage(`帮我找${productName}`);
        }
    }
}

// Initialize on page load
document.addEventListener('DOMContentLoaded', () => {
    window.shoppingApp = new ShoppingApp();
});
