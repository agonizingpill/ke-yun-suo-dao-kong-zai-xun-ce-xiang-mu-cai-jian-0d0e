import {request} from './http.js';

export const signIn = data => request('/auth/login', {method:'POST', data});

export function withSession(token) {
  const get = path => request(path, {token});
  const post = (path, data) => request(path, {token, data, method:'POST'});
  return {
    catalog: () => get('/catalog'),
    runs: (shift = '') => get(`/runs${shift ? '?shift=' + encodeURIComponent(shift) : ''}`),
    panels: () => get('/panels'),
    joints: () => get('/joints'),
    trials: panel => get(`/trials${panel ? '?panel_id=' + panel : ''}`),
    logRun: data => post('/runs', data),
    propose: data => post('/panels', data),
    issue: (id, confirmed) => post(`/panels/${id}/issue`, {confirm_shadow:confirmed}),
    proposeJoint: data => post('/joints', data),
    issueJoint: (id, confirmed) => post(`/joints/${id}/issue`, {confirm_shadow:confirmed}),
    report: data => post('/trials', data),
    review: (id, data) => post(`/trials/${id}/review`, data),
  };
}
