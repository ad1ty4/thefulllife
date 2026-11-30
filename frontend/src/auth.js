import { Amplify } from 'aws-amplify';
import 'aws-amplify/auth/enable-oauth-listener';

const redirect = import.meta.env.VITE_REDIRECT_URL;

Amplify.configure({
  Auth: {
    Cognito: {
      userPoolId: import.meta.env.VITE_COGNITO_USER_POOL_ID,
      userPoolClientId: import.meta.env.VITE_COGNITO_CLIENT_ID,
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
