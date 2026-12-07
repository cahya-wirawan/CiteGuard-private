/* Whether a user has seen the welcome page (src/pages/WelcomePage.tsx), kept per
   user in this browser's localStorage; nothing is stored on the server. */

export const seenKey = (userId: string) => `citeguard:welcome-seen:${userId}`;

export function hasSeenWelcome(userId: string): boolean {
  try {
    return localStorage.getItem(seenKey(userId)) === "1";
  } catch {
    // Without storage, never send the user here on its own.
    return true;
  }
}

export function markWelcomeSeen(userId: string) {
  try {
    localStorage.setItem(seenKey(userId), "1");
  } catch {
    // Nothing to remember it in; hasSeenWelcome says seen anyway.
  }
}
