// The headless test Chrome's DevTools port. Never 9222: that is the owner's own Chrome, with remote debugging on (oc 79109).
export const CDP_PORT = Number(process.env.CDP_PORT) || 9333;
