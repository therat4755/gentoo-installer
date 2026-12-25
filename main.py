#!/usr/bin/env python3
"""Experimental Gentoo UEFI VM installer. Run from a Linux live session as root."""
import hashlib, json, os, re, shutil, subprocess, threading, urllib.request
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox

BASE='https://distfiles.gentoo.org/releases/amd64/autobuilds/'
TARGET=Path('/mnt/gentoo-gui-target')
LOG=Path('/tmp/gentoo-gui-installer.log')

def run(args, log, input_data=None):
    log('$ '+' '.join(str(x) for x in args))
    proc=subprocess.run(args,input=input_data,text=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    log(proc.stdout[-12000:])
    if proc.returncode: raise RuntimeError('Command failed (%s): %s'%(proc.returncode,' '.join(map(str,args))))
    return proc.stdout

def chroot(args,log,input_data=None):
    return run(['chroot',str(TARGET),'/usr/bin/env','PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin']+args,log,input_data)

def download(url,path,log):
    log('Downloading '+url)
    with urllib.request.urlopen(url,timeout=45) as response, open(path,'wb') as out:
        shutil.copyfileobj(response,out)

def install(disk,username,password,hostname,desktop,log):
    mounts=[]
    def mount(*args):
        run(['mount']+list(args),log)
        mounts.append(args[-1])
    try:
        if os.geteuid()!=0: raise RuntimeError('Run as root.')
        if not Path('/sys/firmware/efi').exists(): raise RuntimeError('Boot the live ISO in UEFI mode.')
        if not re.fullmatch(r'[a-z_][a-z0-9_-]{0,30}',username): raise RuntimeError('Invalid username')
        if not re.fullmatch(r'[a-z][a-z0-9-]{0,30}',hostname): raise RuntimeError('Invalid hostname')
        if len(password)<6: raise RuntimeError('Password must have at least 6 characters')
        if not disk.startswith('/dev/') or not Path(disk).exists(): raise RuntimeError('Invalid disk')
        info=json.loads(run(['lsblk','-J','-b','-o','NAME,PATH,TYPE,SIZE,RM,MOUNTPOINTS'],log))
        devices=[x for x in info['blockdevices'] if x['path']==disk and x['type']=='disk']
        if len(devices)!=1 or int(devices[0]['size'])<20*1024**3: raise RuntimeError('Choose a disk of at least 20 GiB')
        def hasmount(node):
            return any(node.get('mountpoints') or []) or any(hasmount(c) for c in node.get('children',[]))
        if hasmount(devices[0]): raise RuntimeError('Disk has mounted partitions; refusing to wipe.')
        if TARGET.is_mount(): raise RuntimeError('Target is already mounted.')
        for cmd in ('sgdisk','partprobe','mkfs.vfat','mkfs.ext4','mkswap','mount','chroot','tar','curl','lsblk'):
            if not shutil.which(cmd): raise RuntimeError('Missing live ISO utility: '+cmd)
        log('ERASING '+disk)
        run(['sgdisk','--zap-all',disk],log)
        run(['sgdisk','-n','1:1MiB:+1GiB','-t','1:ef00','-c','1:EFI','-n','2:0:+4GiB','-t','2:8200','-c','2:swap','-n','3:0:0','-t','3:8300','-c','3:root',disk],log)
        run(['partprobe',disk],log)
        run(['udevadm','settle'],log)
        suffix='p' if disk[-1].isdigit() else ''
        esp,swap,root=[disk+suffix+str(n) for n in (1,2,3)]
        run(['mkfs.vfat','-F','32',esp],log)
        run(['mkswap',swap],log)
        run(['mkfs.ext4','-F',root],log)
        TARGET.mkdir(parents=True,exist_ok=True)
        mount(root,str(TARGET))
        (TARGET/'boot/efi').mkdir(parents=True,exist_ok=True)
        mount(esp,str(TARGET/'boot/efi'))
        pointer=urllib.request.urlopen(BASE+'latest-stage3-amd64-openrc.txt',timeout=45).read().decode()
        matches=[line.split()[0] for line in pointer.splitlines() if line and not line.startswith('#') and 'stage3-' in line]
        if not matches: raise RuntimeError('Could not resolve current stage3')
        name=matches[0]
        if not re.fullmatch(r'[a-zA-Z0-9_./+-]+\.tar\.xz',name) or '..' in name: raise RuntimeError('Unsafe stage3 path')
        archive=Path('/tmp')/Path(name).name
        download(BASE+name,archive,log)
        digest=urllib.request.urlopen(BASE+name+'.DIGESTS',timeout=45).read().decode()
        actual=hashlib.sha512(archive.read_bytes()).hexdigest()
        if not any(actual in line and 'SHA512' not in line for line in digest.splitlines()):
            raise RuntimeError('Stage3 SHA512 digest mismatch')
        log('Stage3 SHA512 verified against downloaded DIGESTS (not a signature verification).')
        run(['tar','xpf',str(archive),'--xattrs-include=*.*','--numeric-owner','-C',str(TARGET)],log)
        (TARGET/'etc/resolv.conf').write_bytes(Path('/etc/resolv.conf').read_bytes())
        for source,dest,bind in [('/dev','dev',True),('/proc','proc',False),('/sys','sys',True),('/run','run',True)]:
            d=str(TARGET/dest)
            Path(d).mkdir(exist_ok=True)
            mount(*(['--rbind',source,d] if bind else ['-t','proc','proc',d]))
            if bind: run(['mount','--make-rslave',d],log)
        make=TARGET/'etc/portage/make.conf'
        with make.open('a') as f:
            f.write('\nGRUB_PLATFORMS="efi-64"\nFEATURES="${FEATURES} getbinpkg"\n')
        conf=TARGET/'etc/portage/binrepos.conf'
        conf.mkdir(parents=True,exist_ok=True)
        (conf/'gentoo.conf').write_text('[gentoo]\npriority = 1\nsync-uri = https://distfiles.gentoo.org/releases/amd64/binpackages/23.0/x86-64\nlocation = /var/cache/binhost/gentoo\nverify-signature = true\n')
        (TARGET/'etc/hostname').write_text(hostname+'\n')
        (TARGET/'etc/hosts').write_text('127.0.0.1 localhost\n127.0.1.1 '+hostname+'\n')
        (TARGET/'etc/fstab').write_text(f'{root} / ext4 defaults 0 1\n{esp} /boot/efi vfat umask=0077 0 2\n{swap} none swap sw 0 0\n')
        chroot(['emerge-webrsync'],log)
        profiles={'None':None,'Xfce':'default/linux/amd64/23.0/desktop','KDE Plasma':'default/linux/amd64/23.0/desktop/plasma','GNOME':'default/linux/amd64/23.0/desktop/gnome'}
        if desktop not in profiles: raise RuntimeError('Invalid desktop')
        if profiles[desktop]: chroot(['eselect','profile','set',profiles[desktop]],log)
        chroot(['emerge','--getbinpkgonly','--usepkgonly','--oneshot','sys-kernel/gentoo-kernel-bin','sys-boot/grub','sys-boot/efibootmgr','net-misc/networkmanager','app-admin/sudo'],log)
        if desktop!='None':
            packages={
                'Xfce':['xfce-base/xfce4-meta','x11-misc/lightdm','gui-libs/display-manager-init','x11-base/xorg-server','sys-auth/elogind','sys-apps/dbus'],
                'KDE Plasma':['kde-plasma/plasma-meta','x11-misc/sddm','gui-libs/display-manager-init','sys-auth/elogind','sys-apps/dbus'],
                'GNOME':['gnome-base/gnome','gnome-base/gdm','gui-libs/display-manager-init','sys-auth/elogind','sys-apps/dbus']}
            log('Installing '+desktop+' (binary-only)')
            chroot(['emerge','--getbinpkgonly','--usepkgonly']+packages[desktop],log)
            manager={'Xfce':'lightdm','KDE Plasma':'sddm','GNOME':'gdm'}[desktop]
            (TARGET/'etc/conf.d/display-manager').write_text('CHECKVT=7\nDISPLAYMANAGER="'+manager+'"\n')
            for service,level in [('display-manager','default'),('dbus','default'),('elogind','boot')]:
                chroot(['rc-update','add',service,level],log)
        chroot(['rc-update','add','NetworkManager','default'],log)
        chroot(['useradd','-m','-G','wheel,audio,video','-s','/bin/bash',username],log)
        chroot(['chpasswd'],log,'root:'+password+'\n'+username+':'+password+'\n')
        sudoers=TARGET/'etc/sudoers.d/10-wheel'
        sudoers.parent.mkdir(exist_ok=True)
        sudoers.write_text('%wheel ALL=(ALL:ALL) ALL\n')
        sudoers.chmod(0o440)
        chroot(['grub-install','--target=x86_64-efi','--efi-directory=/boot/efi','--bootloader-id=Gentoo','--removable'],log)
        chroot(['grub-mkconfig','-o','/boot/grub/grub.cfg'],log)
        log('SUCCESS: Gentoo installed. Desktop: '+desktop)
    finally:
        for m in reversed(mounts):
            subprocess.run(['umount','-R',m],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)

class App:
    def __init__(self,root):
        self.root=root;root.title('Gentoo VM Installer - Experimental');root.geometry('760x620')
        self.disk=tk.StringVar();self.user=tk.StringVar(value='gentoo');self.host=tk.StringVar(value='gentoo-vm');self.password=tk.StringVar();self.desktop=tk.StringVar(value='Xfce')
        frm=ttk.Frame(root,padding=18);frm.pack(fill='both',expand=True)
        ttk.Label(frm,text='Install Gentoo (UEFI VM)',font=('Sans',19,'bold')).pack(anchor='w')
        ttk.Label(frm,text='WARNING: Wipes the entire selected disk. Binary-only packages; may fail if unavailable.',foreground='#b33').pack(anchor='w',pady=8)
        ttk.Label(frm,text='Target disk (20 GiB minimum):').pack(anchor='w')
        self.combo=ttk.Combobox(frm,textvariable=self.disk,state='readonly',width=72);self.combo.pack(fill='x')
        ttk.Button(frm,text='Refresh disks',command=self.refresh).pack(anchor='w',pady=5)
        for label,var,secret in [('Username',self.user,False),('Hostname',self.host,False),('Root and user password',self.password,True)]:
            ttk.Label(frm,text=label).pack(anchor='w');ttk.Entry(frm,textvariable=var,show='*' if secret else '').pack(fill='x',pady=(0,7))
        ttk.Label(frm,text='Desktop environment:').pack(anchor='w')
        ttk.Combobox(frm,textvariable=self.desktop,values=['None','Xfce','KDE Plasma','GNOME'],state='readonly').pack(fill='x',pady=(0,7))
        self.confirm=tk.BooleanVar()
        ttk.Checkbutton(frm,text='I understand ALL data on the selected disk will be destroyed',variable=self.confirm).pack(anchor='w',pady=5)
        self.start=ttk.Button(frm,text='Erase disk and install Gentoo',command=self.begin);self.start.pack(anchor='w',pady=6)
        self.text=tk.Text(frm,height=15,wrap='word');self.text.pack(fill='both',expand=True)
        self.refresh()
    def refresh(self):
        try:
            data=json.loads(subprocess.check_output(['lsblk','-J','-b','-o','PATH,TYPE,SIZE,MODEL,RM,MOUNTPOINTS'],text=True))
            self.choices={}
            for d in data['blockdevices']:
                if d['type']=='disk' and int(d['size'])>=20*1024**3 and not d.get('rm'):
                    label=f"{d['path']} | {int(d['size'])//(1024**3)} GiB | {d.get('model') or 'Virtual disk'}"
                    self.choices[label]=d['path']
            self.combo['values']=list(self.choices)
            self.disk.set('')
        except Exception as e: messagebox.showerror('Disk detection failed',str(e))
    def log(self,line):
        with LOG.open('a') as f:f.write(str(line)+'\n')
        self.root.after(0,lambda:self.show(str(line)))
    def show(self,line):
        self.text.insert('end',line+'\n');self.text.see('end')
    def begin(self):
        selected=self.choices.get(self.disk.get())
        if not selected or not self.confirm.get() or not self.password.get():
            messagebox.showerror('Missing information','Choose a disk, enter a password, and confirm the wipe.');return
        if not messagebox.askyesno('FINAL DESTRUCTIVE CONFIRMATION',f'Permanently erase {selected} and install Gentoo?'):
            return
        self.start.config(state='disabled')
        def worker():
            try:
                install(selected,self.user.get(),self.password.get(),self.host.get(),self.desktop.get(),self.log)
                self.root.after(0,lambda:messagebox.showinfo('Finished','Installation completed. Shut down and boot from the virtual disk.'))
            except Exception as e:
                self.log('FAILED: '+str(e))
                self.root.after(0,lambda:messagebox.showerror('Installation failed',str(e)+'\nLog: '+str(LOG)))
            finally:self.root.after(0,lambda:self.start.config(state='normal'))
        threading.Thread(target=worker,daemon=True).start()

if __name__=='__main__':
    root=tk.Tk();App(root);root.mainloop()
