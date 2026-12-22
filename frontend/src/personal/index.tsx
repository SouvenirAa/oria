import {useMemo} from 'react';
import type {Props} from './common';
import {withPendingWrites} from './idempotency';
import {Preferences} from './Preferences';
import {Methods} from './Methods';
import {Automations} from './Automations';
import {Saved} from './Saved';
import {Admin} from './Admin';
import './personal.css';
export type {MethodBinding} from './common';
export function PersonalPage({page,client,...rest}:Props&{page:'saved'|'preferences'|'methods'|'automations'|'admin'}) {
  const safeClient=useMemo(()=>withPendingWrites(client),[client]);
  const props={...rest,client:safeClient};
  if(page==='preferences')return <Preferences {...props}/>;
  if(page==='methods')return <Methods {...props}/>;
  if(page==='automations')return <Automations {...props}/>;
  if(page==='admin')return <Admin {...props}/>;
  return <Saved {...props}/>;
}
