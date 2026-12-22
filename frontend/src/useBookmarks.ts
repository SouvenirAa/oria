import {useEffect,useMemo,useSyncExternalStore} from 'react';
import type {Client} from './api';
import {Bookmarks} from './bookmarks';

export function useBookmarks(client:Client){
 const store=useMemo(()=>new Bookmarks(client),[client]);
 const state=useSyncExternalStore(store.subscribe,store.snapshot);
 useEffect(()=>{void store.refresh();},[store]);
 return {...state,save:store.save,remove:store.remove,refresh:store.refresh};
}
