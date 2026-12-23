package com.example.mwlocal;

import android.content.Context;
import android.os.SystemClock;
import android.util.Base64;
import org.json.JSONObject;
import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Consumer;
import java.util.zip.DeflaterOutputStream;

/** Single-use local channel. Only the signed APK's worker is sent through Termux RUN_COMMAND.
 * Prompts, command text, files and output travel on the authenticated loopback socket. */
final class PhoneBridge {
    private static final int MAX_JSON=24*1024*1024, MAX_FILE=128*1024*1024;
    private static final SecureRandom RANDOM=new SecureRandom();
    private static volatile String worker;
    private static byte[] asset(Context ctx,String file) throws IOException {
        try(InputStream f=ctx.getAssets().open(file); ByteArrayOutputStream out=new ByteArrayOutputStream()){
            byte[] b=new byte[16384];int n;
            while((n=f.read(b))!=-1)out.write(b,0,n);
            return out.toByteArray();
        }
    }
    private static String module(Context ctx,String file,String name) throws IOException {
        ByteArrayOutputStream data=new ByteArrayOutputStream();
        try(DeflaterOutputStream compressed=new DeflaterOutputStream(data)){compressed.write(asset(ctx,file));}
        String encoded=Base64.encodeToString(data.toByteArray(),Base64.NO_WRAP);
        return name+"=types.ModuleType('"+name+"')\nsys.modules['"+name+"']="+name+
            "\nexec(compile(zlib.decompress(base64.b64decode('"+encoded+"')),'"+file+"','exec'),"+name+".__dict__)\n";
    }
    private static String worker(Context c) throws IOException {
        if(worker==null)worker="import sys,types,zlib,base64,os\n"+
            module(c,"mobile_cli.py","mobile_cli")+module(c,"phone_worker.py","phone_worker");
        return worker;
    }
    static String project(String id) throws IOException {
        if(!id.matches("[A-Za-z0-9_-]{1,64}"))throw new IOException("项目 ID 无效");
        return id;
    }
    static void open(Context c,String id,String kind,String action) throws Exception {
        if(!kind.matches("codex|claude|qoder|bash") || !action.matches("login|open|status"))
            throw new IOException("不支持的开发会话");
        String script=worker(c)+"\nroot=phone_worker.workspace(sys.argv[1])\nos.chdir(root)\n"
            +"os.environ['PATH']=os.path.expanduser('~/.local/bin')+':'+os.environ['PREFIX']+'/bin:/system/bin'\n"
            +"a=[os.environ['PREFIX']+'/bin/bash','-i'] if sys.argv[2]=='bash' else mobile_cli.interactive(sys.argv[2],sys.argv[3],str(root))\n"
            +"os.execvp(a[0],a)\n";
        Termux.run(c,Termux.BIN+"/python",new String[]{"-I","-S","-c",script,project(id),kind,action},
                   Termux.HOME,true,"MW · "+kind);
    }
    static void install(Context c,String kind) throws Exception {
        if(!kind.matches("base|codex|claude|qoder"))throw new IOException("安装类型无效");
        String script=new String(asset(c,"setup.sh"),StandardCharsets.UTF_8);
        Termux.run(c,Termux.BIN+"/bash",new String[]{"--noprofile","--norc","-c",script,"mw-setup",kind},
            Termux.HOME,true,"MW · "+kind);
    }
    private static void send(DataOutputStream out,byte[] data,int n)throws IOException{
        out.writeInt(n);out.write(data,0,n);
    }
    private static byte[] frame(DataInputStream in,int max)throws IOException{
        int n=in.readInt();
        if(n<0||n>max)throw new IOException("开发环境返回的数据过大");
        byte[] data=new byte[n];in.readFully(data);return data;
    }
    private static void upload(DataOutputStream data,InputStream src)throws IOException{
        if(src==null)throw new IOException("无法读取所选文件");
        byte[] buf=new byte[65536];int n,total=0;
        while((n=src.read(buf))!=-1){
            if(n==0)continue;
            if((total+=n)>MAX_FILE)throw new IOException("导入上限 128 MiB");
            send(data,buf,n);
        }
        data.writeInt(0);
    }
    private static void download(DataInputStream data,OutputStream dest)throws IOException{
        if(dest==null)throw new IOException("无法写入目标文件");
        int total=0;
        for(;;){
            byte[] part=frame(data,65536);
            if(part.length==0)break;
            if((total+=part.length)>MAX_FILE)throw new IOException("导出上限 128 MiB");
            dest.write(part);
        }
        dest.flush();
    }
    private static Socket connected(ServerSocket server,byte[] token,AtomicBoolean cancel)throws IOException{
        long end=SystemClock.elapsedRealtime()+18000;
        server.setSoTimeout(250);
        while(SystemClock.elapsedRealtime()<end){
            if(cancel.get()||Thread.currentThread().isInterrupted())throw new InterruptedIOException("已停止");
            Socket s;
            try{s=server.accept();}catch(SocketTimeoutException retry){continue;}
            try{
                s.setSoTimeout(1100);
                byte[] got=new byte[token.length];new DataInputStream(s.getInputStream()).readFully(got);
                if(MessageDigest.isEqual(token,got))return s;
            }catch(IOException ignored){}
            try{s.close();}catch(IOException ignored){}
        }
        throw new IOException("未收到 Termux 响应。请先初始化、授权并安装 Python，再点「检查环境」。");
    }
    static JSONObject call(Context c,String id,String name,JSONObject args,AtomicBoolean cancel,
                           Consumer<String> stream,InputStream source,OutputStream target) throws Exception {
        if(!name.matches("shell|workspace|list_files|read_file|write_file|search_files|mkdir|upload|download|cli|cliStatus"))
            throw new IOException("未启用该开发工具");
        if((name.equals("cli")||name.equals("cliStatus"))&&!args.getString("kind").matches("codex|claude|qoder"))
            throw new IOException("请选择 Codex、Claude Code 或 Qoder");
        JSONObject q=new JSONObject().put("project",project(id)).put("name",name).put("args",args);
        if("shell".equals(name) && args.optBoolean("includeDevice"))
            q.put("device",Handset.info(c));
        byte[] body=q.toString().getBytes(StandardCharsets.UTF_8);
        if(body.length>MAX_JSON)throw new IOException("发送内容过大");
        byte[] secret=new byte[32];RANDOM.nextBytes(secret);
        StringBuilder hex=new StringBuilder();
        for(byte b:secret)hex.append(Integer.toHexString(256+(b&255)).substring(1));
        try(ServerSocket server=new ServerSocket(0,4,InetAddress.getByName("127.0.0.1"))){
            String code=worker(c)+"\nphone_worker.main(mobile_cli)\n";
            Termux.startWorker(c,new String[]{"-I","-S","-c",code,
                String.valueOf(server.getLocalPort()),hex.toString()},"MW · "+name,cancel);
            try(Socket socket=connected(server,secret,cancel)){
                server.close();
                int timeout="cli".equals(name)?1800:"shell".equals(name)?600:150;
                socket.setSoTimeout((timeout+15)*1000);
                AtomicBoolean done=new AtomicBoolean();
                Thread watch=new Thread(()->{
                    try {
                        final long end=SystemClock.elapsedRealtime()+(timeout+25)*1000L;
                        while(!done.get()&&!cancel.get()&&SystemClock.elapsedRealtime()<end)Thread.sleep(90);
                        if(!done.get())socket.close();
                    }catch(InterruptedException|IOException ignored){}
                },"mw-termux-stop");
                watch.setDaemon(true);watch.start();
                try{
                    DataInputStream in=new DataInputStream(new BufferedInputStream(socket.getInputStream()));
                    DataOutputStream out=new DataOutputStream(new BufferedOutputStream(socket.getOutputStream()));
                    send(out,body,body.length);out.flush();
                    for(;;){
                        JSONObject event=new JSONObject(new String(frame(in,MAX_JSON),StandardCharsets.UTF_8));
                        if(event.has("result"))return event.getJSONObject("result");
                        if(event.has("error"))throw new IOException(event.getString("error"));
                        if(event.has("chunk")){
                            if(stream!=null)stream.accept(event.getString("chunk"));
                        }else if(event.optBoolean("upload")&&"upload".equals(name)){
                            upload(out,source);out.flush();
                        }else if(event.optBoolean("download")&&"download".equals(name)){
                            download(in,target);
                        }else throw new IOException("开发环境回执格式无效");
                    }
                } catch(SocketException|EOFException e){
                    throw new IOException(cancel.get()?"已停止":"开发环境连接中断，请先核对项目和任务状态");
                } finally {done.set(true);watch.interrupt();}
            }
        }
    }
}
