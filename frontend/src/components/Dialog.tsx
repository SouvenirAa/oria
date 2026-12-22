import {useEffect,useId,useRef,type ReactNode} from 'react';
import {X} from 'lucide-react';
export function Dialog({title,close,children,footer,wide=false,description,className=''}:{title:string;close:()=>void;children:ReactNode;footer?:ReactNode;wide?:boolean;description?:string;className?:string}){
 const ref=useRef<HTMLDialogElement>(null),id=useId();
 useEffect(()=>{const old=document.activeElement as HTMLElement|null;ref.current?.showModal();return()=>{ref.current?.close();if(old?.isConnected)old.focus({preventScroll:true});};},[]);
 return <dialog ref={ref} className={`ui-dialog ${wide?'ui-dialog-wide':''} ${className}`} aria-labelledby={id} onCancel={e=>{e.preventDefault();close();}} onClick={e=>{if(e.target===e.currentTarget)close();}}><header className="ui-dialog-header"><div><h2 id={id}>{title}</h2>{description&&<p className="muted">{description}</p>}</div><button type="button" className="btn icon" aria-label={`关闭${title}`} onClick={close}><X size={18}/></button></header><div className="ui-dialog-body">{children}</div>{footer&&<footer className="ui-dialog-footer">{footer}</footer>}</dialog>;
}
