declare const Redoc: {init: (url: string, options: object, element: HTMLElement) => void};
declare function SwaggerUIBundle(options: object): void;

const schema = '/api/openapi.json';
if (location.pathname === '/api/redoc') {
  Redoc.init(schema, {disableGoogleFont: true}, document.getElementById('api-reference')!);
} else {
  SwaggerUIBundle({url: schema, dom_id: '#api-reference', validatorUrl: null, deepLinking: true});
}
