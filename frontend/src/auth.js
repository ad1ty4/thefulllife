import { Amplify } from 'aws-amplify';
import 'aws-amplify/auth/enable-oauth-listener';

const redirect = import.meta.env.VITE_REDIRECT_URL;

Amplify.configure({
  Auth: {
    Cognito: {
      userPoolId: import.meta.env.VITE_COGNITO_USER_POOL_ID,
      userPoolClientId: import.meta.env.VITE_COGNITO_CLIENT_ID,
      // Local only (infra/local): Cognito's API on AWS Emulator, for token refresh and sign-out.
      // Unset in prod, where Amplify derives it from the pool's Region.
      ...(import.meta.env.VITE_COGNITO_ENDPOINT && {
        userPoolEndpoint: import.meta.env.VITE_COGNITO_ENDPOINT,
      }),
      loginWith: {
        oauth: {
          domain: import.meta.env.VITE_COGNITO_DOMAIN,
          scopes: ['openid', 'email', 'profile'],
          redirectSignIn: [redirect],
          redirectSignOut: [redirect],
          responseType: 'code',
        },
      },
    },
  },
});

export const facebookEnabled = import.meta.env.VITE_ENABLE_FACEBOOK === 'true';

// Local only (infra/local): sign in with email and password on the user pool's own page, as
// the emulator can't federate to Google or Facebook. Never set in a prod build.
export const localSignIn = import.meta.env.VITE_LOCAL_SIGN_IN === 'true';
