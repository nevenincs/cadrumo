import { createContext, useContext } from "react";

// Where a refusal that needs the profile's Google account sends the person:
// the window's own Google sign-in, which goes through Google's page and
// creates the profile's Drive folder. The window offers the door only while
// the person is signed in and the account can be signed into now.

/** Starts the profile's Google sign-in. */
export type GoogleSignInDoor = () => void;

export const GoogleSignInContext = createContext<GoogleSignInDoor | null>(null);

/** The way to the Google sign-in for a served step, or null where the window
 * offers none now. */
export function useGoogleSignInDoor(): GoogleSignInDoor | null {
  return useContext(GoogleSignInContext);
}
