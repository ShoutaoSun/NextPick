
export class SessionService {
    constructor() {
        this.sessionId = null;
        this.userId = null;
        this.userName = null;
    }

    initialize() {
        const urlParams = new URLSearchParams(window.location.search);
        const userName = urlParams.get('name') || '';
        this.userName = userName;

        const usernameDisplay = document.getElementById('username-display');
        if (usernameDisplay) {
            usernameDisplay.textContent = userName;
            usernameDisplay.closest('.user-info').hidden = !userName.trim();
        }

        // Every page load is a new conversation. An earlier one is picked from the Context tab.
        this.userId = (urlParams.get('name') || 'user').toLowerCase();

        const homeLink = document.querySelector('.site-logo a');
        if (homeLink && urlParams.has('name')) {
            homeLink.href = `/app?${new URLSearchParams({ name: userName })}`;
        }

        return this.startNewSession();
    }

    startNewSession() {
        this.sessionId = `${this.userId}-${crypto.randomUUID()}`;

        return {
            userId: this.userId,
            sessionId: this.sessionId,
            userName: this.userName
        };
    }

    switchSession(sessionId) {
        this.sessionId = sessionId;
    }

    getSessionId() {
        return this.sessionId;
    }

}
