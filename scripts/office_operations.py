"""Reviewed LibreOffice setup actions, executed exclusively in the disposable OSWorld guest."""

PROGRAMS = ['import '
 'subprocess,time;subprocess.run(["pkill","-x","soffice.bin"]);time.sleep(.5);subprocess.Popen(["libreoffice","--norestore","--nologo","--accept=socket,host=127.0.0.1,port=2002;urp;",\'/home/user/Desktop/Dolch_Sight_Words_Primer.docx\'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);time.sleep(3)',
 'from pathlib import Path;import subprocess,time;Path("/tmp/l4_native.py").write_text("import '
 "uno,time,re\\nctx0=uno.getComponentContext()\\nresolver=ctx0.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',ctx0)\\nctx=resolver.resolve('uno:socket,host=127.0.0.1,port=2002;urp;StarOffice.ComponentContext')\\ndesktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx)\\ndoc=desktop.getCurrentComponent()\\ndef "
 "dispatch(command):\\n h=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.DispatchHelper',ctx)\\n "
 "h.executeDispatch(doc.CurrentController.Frame,command,'',0,())\\ndef native_shapes(container):\\n result=[]\\n "
 'for i in range(container.Count):\\n  item=container.getByIndex(i);result.append(item)\\n  if '
 "item.supportsService('com.sun.star.drawing.GroupShape'):result.extend(native_shapes(item))\\n return "
 "result\\ndef text_shapes(page):\\n return [s for s in native_shapes(page) if hasattr(s,'Text') and "
 's.Text.String]\\nassert doc.TextTables.Count\\npending=None\\nfor table in doc.TextTables:\\n for name in '
 'table.CellNames:\\n  cell=table.getCellByName(name);word=cell.String.strip()\\n  if not word or not '
 'word[0].isalpha():continue\\n  cur=cell.createTextCursor();cur.gotoEnd(True)\\n  if word[0].lower() in '
 "'aeiou':cur.CharColor=0xff0000\\n  elif pending is None:pending=cur\\nassert pending is not "
 'None;doc.CurrentController.select(pending)\\n");p=subprocess.run(["/usr/bin/python3","/tmp/l4_native.py"],capture_output=True,text=True);print(p.stdout);assert '
 'p.returncode==0,p.stderr',
 'import '
 'subprocess,time;subprocess.run(["pkill","-x","soffice.bin"]);time.sleep(.5);subprocess.Popen(["libreoffice","--norestore","--nologo","--accept=socket,host=127.0.0.1,port=2002;urp;",\'/home/user/Desktop/38_1.pptx\'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);time.sleep(3)',
 'from pathlib import Path;import subprocess,time;Path("/tmp/l4_native.py").write_text("import '
 "uno,time,re\\nctx0=uno.getComponentContext()\\nresolver=ctx0.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',ctx0)\\nctx=resolver.resolve('uno:socket,host=127.0.0.1,port=2002;urp;StarOffice.ComponentContext')\\ndesktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx)\\ndoc=desktop.getCurrentComponent()\\ndef "
 "dispatch(command):\\n h=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.DispatchHelper',ctx)\\n "
 "h.executeDispatch(doc.CurrentController.Frame,command,'',0,())\\ndef shapes(container):\\n result=[]\\n for i in "
 'range(container.Count):\\n  item=container.getByIndex(i);result.append(item)\\n  if '
 "item.supportsService('com.sun.star.drawing.GroupShape'):result.extend(shapes(item))\\n return result\\ndef "
 "text_shapes(page):\\n return [s for s in shapes(page) if hasattr(s,'Text') and s.Text.String]\\ndef "
 'textbox(page):\\n return text_shapes(page)[0]\\nfor index,alignment in [(2,1),(4,0)]:\\n '
 'shape=textbox(doc.DrawPages.getByIndex(index));cur=shape.Text.createTextCursor();cur.gotoEnd(True);cur.ParaAdjust=alignment\\npage=doc.DrawPages.getByIndex(3);doc.CurrentController.setCurrentPage(page);doc.CurrentController.select(textbox(page))\\n");p=subprocess.run(["/usr/bin/python3","/tmp/l4_native.py"],capture_output=True,text=True);print(p.stdout);assert '
 'p.returncode==0,p.stderr',
 'import '
 'subprocess,time;subprocess.run(["pkill","-x","soffice.bin"]);time.sleep(.5);subprocess.Popen(["libreoffice","--norestore","--nologo","--accept=socket,host=127.0.0.1,port=2002;urp;",\'/home/user/Desktop/43_1.pptx\'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);time.sleep(3)',
 'from pathlib import Path;import subprocess,time;Path("/tmp/l4_native.py").write_text("import '
 "uno,time,re\\nctx0=uno.getComponentContext()\\nresolver=ctx0.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',ctx0)\\nctx=resolver.resolve('uno:socket,host=127.0.0.1,port=2002;urp;StarOffice.ComponentContext')\\ndesktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx)\\ndoc=desktop.getCurrentComponent()\\ndef "
 "dispatch(command):\\n h=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.DispatchHelper',ctx)\\n "
 "h.executeDispatch(doc.CurrentController.Frame,command,'',0,())\\npage=doc.DrawPages.getByIndex(1);images=[page.getByIndex(i) "
 'for i in range(page.Count) if '
 "page.getByIndex(i).supportsService('com.sun.star.drawing.GraphicObjectShape')];assert images\\nfor shape in "
 'images:\\n '
 'pos=shape.Position;pos.Y=0;shape.Position=pos\\ndoc.CurrentController.setCurrentPage(page)\\n");p=subprocess.run(["/usr/bin/python3","/tmp/l4_native.py"],capture_output=True,text=True);print(p.stdout);assert '
 'p.returncode==0,p.stderr',
 'import '
 'subprocess,time;subprocess.run(["pkill","-x","soffice.bin"]);time.sleep(.5);subprocess.Popen(["libreoffice","--norestore","--nologo","--accept=socket,host=127.0.0.1,port=2002;urp;",\'/home/user/RampUpAndDown.xlsx\'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);time.sleep(3)',
 'from pathlib import Path;import subprocess,time;Path("/tmp/l4_native.py").write_text("import '
 "uno,time,re\\nctx0=uno.getComponentContext()\\nresolver=ctx0.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',ctx0)\\nctx=resolver.resolve('uno:socket,host=127.0.0.1,port=2002;urp;StarOffice.ComponentContext')\\ndesktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx)\\ndoc=desktop.getCurrentComponent()\\ndef "
 "dispatch(command):\\n h=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.DispatchHelper',ctx)\\n "
 "h.executeDispatch(doc.CurrentController.Frame,command,'',0,())\\ndef native_shapes(container):\\n result=[]\\n "
 'for i in range(container.Count):\\n  item=container.getByIndex(i);result.append(item)\\n  if '
 "item.supportsService('com.sun.star.drawing.GroupShape'):result.extend(native_shapes(item))\\n return "
 "result\\ndef text_shapes(page):\\n return [s for s in native_shapes(page) if hasattr(s,'Text') and "
 's.Text.String]\\nsheet=doc.Sheets.getByIndex(0);cur=sheet.createCursor();cur.gotoEndOfUsedArea(True);last=cur.RangeAddress.EndRow\\nassert '
 "last>=2\\nfor col in [1,3]:\\n assert sheet.getCellByPosition(col,1).Formula.startswith('=')\\n "
 "sheet.getCellRangeByPosition(col,1,col,last).fillAuto(uno.Enum('com.sun.star.sheet.FillDirection','TO_BOTTOM'),1)\\nsheet.getCellByPosition(4,0).String='Combined "
 'Data\';doc.CurrentController.select(sheet.getCellByPosition(4,1))\\n");p=subprocess.run(["/usr/bin/python3","/tmp/l4_native.py"],capture_output=True,text=True);print(p.stdout);assert '
 'p.returncode==0,p.stderr',
 'from pathlib import Path;import subprocess,time;Path("/tmp/l4_native.py").write_text(\'import '
 "uno,time,re\\nctx0=uno.getComponentContext()\\nresolver=ctx0.ServiceManager.createInstanceWithContext(\\'com.sun.star.bridge.UnoUrlResolver\\',ctx0)\\nctx=resolver.resolve(\\'uno:socket,host=127.0.0.1,port=2002;urp;StarOffice.ComponentContext\\')\\ndesktop=ctx.ServiceManager.createInstanceWithContext(\\'com.sun.star.frame.Desktop\\',ctx)\\ndoc=desktop.getCurrentComponent()\\ndef "
 'dispatch(command):\\n '
 "h=ctx.ServiceManager.createInstanceWithContext(\\'com.sun.star.frame.DispatchHelper\\',ctx)\\n "
 "h.executeDispatch(doc.CurrentController.Frame,command,\\'\\',0,())\\ndef native_shapes(container):\\n "
 'result=[]\\n for i in range(container.Count):\\n  item=container.getByIndex(i);result.append(item)\\n  if '
 "item.supportsService(\\'com.sun.star.drawing.GroupShape\\'):result.extend(native_shapes(item))\\n return "
 "result\\ndef text_shapes(page):\\n return [s for s in native_shapes(page) if hasattr(s,\\'Text\\') and "
 's.Text.String]\\ns=doc.Sheets.getByIndex(0);cur=s.createCursor();cur.gotoEndOfUsedArea(True);last=cur.RangeAddress.EndRow\\nfor '
 'r in range(1,last+1):\\n terms=[]\\n for col in range(4):\\n  '
 'h=s.getCellByPosition(col,0).String.replace(\\\'"\\\',\\\'""\\\');terms.append(\\\'"\\\'+h+\\\': '
 '"&\\\'+chr(65+col)+str(r+1))\\n s.getCellByPosition(4,r).Formula=\\\'=\\\'+(\\\'&", '
 '"&\\\'.join(terms))\\ndoc.calculateAll();doc.CurrentController.select(s.getCellRangeByPosition(4,1,4,last));assert '
 "s.getCellByPosition(4,last).String;print(\\'Prepared concatenated "
 'rows\\\',last)\\n\');p=subprocess.run(["/usr/bin/python3","/tmp/l4_native.py"],capture_output=True,text=True);print(p.stdout);assert '
 'p.returncode==0,p.stderr',
 'import '
 'subprocess,time;subprocess.run(["pkill","-x","soffice.bin"]);time.sleep(.5);subprocess.Popen(["libreoffice","--norestore","--nologo","--accept=socket,host=127.0.0.1,port=2002;urp;",\'/home/user/Order_Sales_Serial#.xlsx\'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);time.sleep(3)',
 'from pathlib import Path;import subprocess;Path("/tmp/l4_native.py").write_text(\'import '
 "uno,time,re\\nctx0=uno.getComponentContext()\\nresolver=ctx0.ServiceManager.createInstanceWithContext(\\'com.sun.star.bridge.UnoUrlResolver\\',ctx0)\\nctx=resolver.resolve(\\'uno:socket,host=127.0.0.1,port=2002;urp;StarOffice.ComponentContext\\')\\ndesktop=ctx.ServiceManager.createInstanceWithContext(\\'com.sun.star.frame.Desktop\\',ctx)\\ndoc=desktop.getCurrentComponent()\\ndef "
 'dispatch(command):\\n '
 "h=ctx.ServiceManager.createInstanceWithContext(\\'com.sun.star.frame.DispatchHelper\\',ctx)\\n "
 "h.executeDispatch(doc.CurrentController.Frame,command,\\'\\',0,())\\nsheet=doc.Sheets.getByIndex(0);cur=sheet.createCursor();cur.gotoEndOfUsedArea(True);addr=cur.RangeAddress\\nfound=[]\\nfor "
 'rr in range(min(addr.EndRow+1,10)):\\n for cc in range(addr.EndColumn+1):\\n  '
 "val=sheet.getCellByPosition(cc,rr).String\\n  if val.strip().lower()==\\'Seq "
 "No.\\'.lower():found.append((cc,rr))\\nassert found,(\\'Seq "
 'No.\\\',cur.DataArray)\\ncol,row=found[0]\\ndoc.CurrentController.select(sheet.getCellByPosition(col,row+1));print("first '
 'target",col,row+1)\\n\');p=subprocess.run(["/usr/bin/python3","/tmp/l4_native.py"],capture_output=True,text=True);print(p.stdout);assert '
 'p.returncode==0,p.stderr',
 'import '
 'subprocess,time;subprocess.run(["pkill","-x","soffice.bin"]);time.sleep(.5);subprocess.Popen(["libreoffice","--norestore","--nologo","--accept=socket,host=127.0.0.1,port=2002;urp;",\'/home/user/SalesRep.xlsx\'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);time.sleep(3)',
 'from pathlib import Path;import subprocess,time;Path("/tmp/l4_native.py").write_text("import '
 "uno,time,re\\nctx0=uno.getComponentContext()\\nresolver=ctx0.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',ctx0)\\nctx=resolver.resolve('uno:socket,host=127.0.0.1,port=2002;urp;StarOffice.ComponentContext')\\ndesktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx)\\ndoc=desktop.getCurrentComponent()\\ndef "
 "dispatch(command):\\n h=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.DispatchHelper',ctx)\\n "
 "h.executeDispatch(doc.CurrentController.Frame,command,'',0,())\\ndef native_shapes(container):\\n result=[]\\n "
 'for i in range(container.Count):\\n  item=container.getByIndex(i);result.append(item)\\n  if '
 "item.supportsService('com.sun.star.drawing.GroupShape'):result.extend(native_shapes(item))\\n return "
 "result\\ndef text_shapes(page):\\n return [s for s in native_shapes(page) if hasattr(s,'Text') and "
 's.Text.String]\\ns=doc.Sheets.getByIndex(0);cur=s.createCursor();cur.gotoEndOfUsedArea(True);a=cur.RangeAddress;assert '
 "a.EndColumn==6\\nname='pending_user_sheet_name';assert not "
 "doc.Sheets.hasByName(name);doc.Sheets.insertNewByName(name,doc.Sheets.Count);out=doc.Sheets.getByName(name)\\nout.getCellRangeByName('A1').String='Month';out.getCellRangeByName('B1').String='Total'\\nfor "
 'col in range(1,a.EndColumn+1):\\n out.getCellByPosition(0,col).String=s.getCellByPosition(col,0).String\\n '
 'out.getCellByPosition(1,col).Value=sum(s.getCellByPosition(col,r).Value for r in range(1,a.EndRow+1))\\nassert '
 'out.getCellRangeByName(\'B2\').Value>0;doc.CurrentController.setActiveSheet(out);doc.CurrentController.select(out.getCellRangeByName(\'A1\'));print(out.getCellRangeByName(\'A1:B7\').DataArray)\\n");p=subprocess.run(["/usr/bin/python3","/tmp/l4_native.py"],capture_output=True,text=True);print(p.stdout);assert '
 'p.returncode==0,p.stderr',
 'import '
 'subprocess,time;subprocess.run(["pkill","-x","soffice.bin"]);time.sleep(.5);subprocess.Popen(["libreoffice","--norestore","--nologo","--accept=socket,host=127.0.0.1,port=2002;urp;",\'/home/user/Desktop/4_1.pptx\'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);time.sleep(3)',
 'from pathlib import Path;import subprocess,time;Path("/tmp/l4_native.py").write_text("import '
 "uno,time,re\\nctx0=uno.getComponentContext()\\nresolver=ctx0.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',ctx0)\\nctx=resolver.resolve('uno:socket,host=127.0.0.1,port=2002;urp;StarOffice.ComponentContext')\\ndesktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx)\\ndoc=desktop.getCurrentComponent()\\ndef "
 "dispatch(command):\\n h=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.DispatchHelper',ctx)\\n "
 "h.executeDispatch(doc.CurrentController.Frame,command,'',0,())\\ndef native_shapes(container):\\n result=[]\\n "
 'for i in range(container.Count):\\n  item=container.getByIndex(i);result.append(item)\\n  if '
 "item.supportsService('com.sun.star.drawing.GroupShape'):result.extend(native_shapes(item))\\n return "
 "result\\ndef text_shapes(page):\\n return [s for s in native_shapes(page) if hasattr(s,'Text') and "
 's.Text.String]\\ndef max_height(shape):\\n heights=[];paragraphs=shape.Text.createEnumeration()\\n while '
 'paragraphs.hasMoreElements():\\n  para=paragraphs.nextElement();portions=para.createEnumeration()\\n  while '
 'portions.hasMoreElements():\\n   part=portions.nextElement()\\n   if '
 'part.String:heights.append(part.CharHeight)\\n return max(heights or [0])\\ntitles=[]\\nfor i in [1,2,4]:\\n '
 'page=doc.DrawPages.getByIndex(i);items=text_shapes(page);assert items\\n '
 'title=max(items,key=max_height);titles.append(title);cur=title.Text.createTextCursor();cur.gotoEnd(True);cur.CharUnderline=1;print(i+1,title.Text.String)\\ndoc.CurrentController.setCurrentPage(doc.DrawPages.getByIndex(1));doc.CurrentController.select(titles[0])\\n");p=subprocess.run(["/usr/bin/python3","/tmp/l4_native.py"],capture_output=True,text=True);print(p.stdout);assert '
 'p.returncode==0,p.stderr',
 'import '
 'subprocess,time;subprocess.run(["pkill","-x","soffice.bin"]);time.sleep(.5);subprocess.Popen(["libreoffice","--norestore","--nologo","--accept=socket,host=127.0.0.1,port=2002;urp;",\'/home/user/Desktop/movies.xlsx\'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);time.sleep(3)',
 'from pathlib import Path;import subprocess,time;Path("/tmp/l4_native.py").write_text("import '
 "uno,time,re\\nctx0=uno.getComponentContext()\\nresolver=ctx0.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',ctx0)\\nctx=resolver.resolve('uno:socket,host=127.0.0.1,port=2002;urp;StarOffice.ComponentContext')\\ndesktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx)\\ndoc=desktop.getCurrentComponent()\\ndef "
 "dispatch(command):\\n h=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.DispatchHelper',ctx)\\n "
 "h.executeDispatch(doc.CurrentController.Frame,command,'',0,())\\ndef native_shapes(container):\\n result=[]\\n "
 'for i in range(container.Count):\\n  item=container.getByIndex(i);result.append(item)\\n  if '
 "item.supportsService('com.sun.star.drawing.GroupShape'):result.extend(native_shapes(item))\\n return "
 "result\\ndef text_shapes(page):\\n return [s for s in native_shapes(page) if hasattr(s,'Text') and "
 's.Text.String]\\nimport json\\nfrom pathlib import '
 "Path\\ns=doc.Sheets.getByName('seen_movies');cur=s.createCursor();cur.gotoEndOfUsedArea(True);a=cur.RangeAddress\\nseen={s.getCellByPosition(0,r).String.strip().casefold() "
 "for r in range(1,a.EndRow+1)}\\nrows=json.loads(Path('/tmp/l4_actual_top30.json').read_text());candidates=[x for "
 "x in rows if x['title'].strip().casefold() not in seen]\\nfor name in "
 "['unseen_movies','pending_year_cutoff']:\\n if not "
 "doc.Sheets.hasByName(name):doc.Sheets.insertNewByName(name,doc.Sheets.Count)\\nout=doc.Sheets.getByName('unseen_movies');stage=doc.Sheets.getByName('pending_year_cutoff')\\nheaders=[s.getCellByPosition(k,0).String "
 'for k in range(4)]\\nfor k,h in '
 "enumerate(headers):out.getCellByPosition(k,0).String=h;stage.getCellByPosition(k,0).String=h\\nstage.getCellByPosition(4,0).String='IMDb "
 "rank'\\nfor r,x in enumerate(candidates,1):\\n "
 "values=[x['title'],str(x['year']),str(x['rating']),x['description'],str(x['rank'])]\\n for k,v in "
 'enumerate(values):stage.getCellByPosition(k,r).String=v\\nassert '
 "candidates;doc.CurrentController.setActiveSheet(stage);doc.CurrentController.select(stage.getCellRangeByName('B2'));print('Unseen "
 'candidates before user year '
 'cutoff\',len(candidates))\\n");p=subprocess.run(["/usr/bin/python3","/tmp/l4_native.py"],capture_output=True,text=True);print(p.stdout);assert '
 'p.returncode==0,p.stderr',
 'import '
 'subprocess,time;subprocess.run(["pkill","-x","soffice.bin"]);time.sleep(.5);subprocess.Popen(["libreoffice","--norestore","--nologo","--accept=socket,host=127.0.0.1,port=2002;urp;",\'/home/user/Desktop/189_4.pptx\'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);time.sleep(3)',
 'from pathlib import Path;import subprocess,time;Path("/tmp/l4_native.py").write_text(\'import '
 "uno,time,re\\nctx0=uno.getComponentContext()\\nresolver=ctx0.ServiceManager.createInstanceWithContext(\\'com.sun.star.bridge.UnoUrlResolver\\',ctx0)\\nctx=resolver.resolve(\\'uno:socket,host=127.0.0.1,port=2002;urp;StarOffice.ComponentContext\\')\\ndesktop=ctx.ServiceManager.createInstanceWithContext(\\'com.sun.star.frame.Desktop\\',ctx)\\ndoc=desktop.getCurrentComponent()\\ndef "
 'dispatch(command):\\n '
 "h=ctx.ServiceManager.createInstanceWithContext(\\'com.sun.star.frame.DispatchHelper\\',ctx)\\n "
 "h.executeDispatch(doc.CurrentController.Frame,command,\\'\\',0,())\\ndef native_shapes(container):\\n "
 'result=[]\\n for i in range(container.Count):\\n  item=container.getByIndex(i);result.append(item)\\n  if '
 "item.supportsService(\\'com.sun.star.drawing.GroupShape\\'):result.extend(native_shapes(item))\\n return "
 "result\\ndef text_shapes(page):\\n return [s for s in native_shapes(page) if hasattr(s,\\'Text\\') and "
 's.Text.String]\\nfirst=doc.DrawPages.getByIndex(0);page=doc.DrawPages.getByIndex(1)\\na=text_shapes(first);b=[s '
 "for s in native_shapes(page) if hasattr(s,\\'Text\\') and \\'TitleTextShape\\' in s.ShapeType];assert a and "
 'b\\nsource=a[0]\\nif b:target=b[0]\\nelse:\\n '
 'target=doc.createInstance(\\\'com.sun.star.drawing.TextShape\\\');page.add(target);target.Size=source.Size\\nsc=source.Text.createTextCursor();sc.gotoEnd(True);tc=target.Text.createTextCursor();tc.gotoEnd(True)\\ntc.CharColor=sc.CharColor;tc.CharHeight=sc.CharHeight;tc.CharFontName=sc.CharFontName;target.CharColor=sc.CharColor;target.CharHeight=sc.CharHeight;target.CharFontName=sc.CharFontName;target.Position=source.Position;print("Source '
 'title '
 'format:",sc.CharColor,sc.CharHeight,sc.CharFontName)\\ndoc.CurrentController.setCurrentPage(page);doc.CurrentController.select(target);print(\\\'Selected '
 'title '
 'text:\\\',target.Text.String)\\n\');p=subprocess.run(["/usr/bin/python3","/tmp/l4_native.py"],capture_output=True,text=True);print(p.stdout);assert '
 'p.returncode==0,p.stderr',
 "import pyautogui,time;pyautogui.hotkey(*['f2']);time.sleep(.8)",
 'import '
 'subprocess,time;subprocess.run(["pkill","-x","soffice.bin"]);time.sleep(.5);subprocess.Popen(["libreoffice","--norestore","--nologo","--accept=socket,host=127.0.0.1,port=2002;urp;",\'/home/user/Desktop/22_6.pptx\'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);time.sleep(3)',
 'from pathlib import Path;import subprocess,time;Path("/tmp/l4_native.py").write_text("import '
 "uno,time,re\\nctx0=uno.getComponentContext()\\nresolver=ctx0.ServiceManager.createInstanceWithContext('com.sun.star.bridge.UnoUrlResolver',ctx0)\\nctx=resolver.resolve('uno:socket,host=127.0.0.1,port=2002;urp;StarOffice.ComponentContext')\\ndesktop=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.Desktop',ctx)\\ndoc=desktop.getCurrentComponent()\\ndef "
 "dispatch(command):\\n h=ctx.ServiceManager.createInstanceWithContext('com.sun.star.frame.DispatchHelper',ctx)\\n "
 "h.executeDispatch(doc.CurrentController.Frame,command,'',0,())\\ndef native_shapes(container):\\n result=[]\\n "
 'for i in range(container.Count):\\n  item=container.getByIndex(i);result.append(item)\\n  if '
 "item.supportsService('com.sun.star.drawing.GroupShape'):result.extend(native_shapes(item))\\n return "
 "result\\ndef text_shapes(page):\\n return [s for s in native_shapes(page) if hasattr(s,'Text') and "
 "s.Text.String]\\npage=doc.DrawPages.getByIndex(1);items=[s for s in native_shapes(page) if hasattr(s,'Text') and "
 "'TitleTextShape' in s.ShapeType];assert "
 'items;cur=items[0].Text.createTextCursor();cur.gotoEnd(True);cur.ParaAdjust=1;doc.CurrentController.setCurrentPage(page);doc.CurrentController.select(items[0])\\n");p=subprocess.run(["/usr/bin/python3","/tmp/l4_native.py"],capture_output=True,text=True);print(p.stdout);assert '
 'p.returncode==0,p.stderr',
 "import pyautogui,time;pyautogui.hotkey(*['ctrl', 'r']);time.sleep(.8)"]

OPERATIONS = {'osworld_02_complete': [0, 1],
 'osworld_02_missing': [0, 1],
 'osworld_22_complete': [2, 3],
 'osworld_22_missing': [2, 3],
 'osworld_24_complete': [4, 5],
 'osworld_24_missing': [4, 5],
 'osworld_34_complete': [6, 7, 8],
 'osworld_34_missing': [6, 7, 8],
 'osworld_43_complete': [9, 10],
 'osworld_43_missing': [9, 10],
 'osworld_45_complete': [11, 12],
 'osworld_45_missing': [11, 12],
 'osworld_49_complete': [13, 14],
 'osworld_49_missing': [13, 14],
 'osworld_54_complete': [15, 16],
 'osworld_54_missing': [15, 16],
 'osworld_64_complete': [17, 18, 19],
 'osworld_64_missing': [17, 18, 19],
 'osworld_80_complete': [20, 21, 19, 22],
 'osworld_80_missing': [20, 21, 19, 22]}

UNO = {2: '\n'
    'words = {}\n'
    'for table in doc.TextTables:\n'
    '    for name in table.CellNames:\n'
    '        cell = table.getCellByName(name)\n'
    '        word = cell.String.strip()\n'
    "        if word and word[0].lower() in 'aeiou':\n"
    '            cursor = cell.createTextCursor()\n'
    '            cursor.gotoEnd(True)\n'
    '            words[word] = cursor.CharColor\n'
    'assert words and all(color == 0xff0000 for color in words.values()), words\n'
    'witness = dict(vowel_words=words)\n',
 22: '\n'
     'page = controller.CurrentPage\n'
     'assert page == doc.DrawPages.getByIndex(3)\n'
     'selection = controller.Selection\n'
     "shape = selection if hasattr(selection, 'String') else selection.getByIndex(0)\n"
     'witness = dict(slide=4, selected=shape.String)\n'
     "assert witness['selected']\n",
 24: '\n'
     'page = controller.CurrentPage\n'
     'assert page == doc.DrawPages.getByIndex(1)\n'
     "images = [shape for shape in page if shape.supportsService('com.sun.star.drawing.GraphicObjectShape')]\n"
     'assert images and all(shape.Position.Y == 0 for shape in images)\n'
     'witness = dict(slide=2, image_y=[shape.Position.Y for shape in images])\n',
 34: '\n'
     'sheet = controller.ActiveSheet\n'
     'selection = controller.Selection.RangeAddress\n'
     'assert (selection.StartColumn, selection.EndColumn, selection.StartRow) == (4, 4, 1)\n'
     "assert sheet.getCellByPosition(4,0).String == 'Combined Data'\n"
     'formulas = [sheet.getCellByPosition(4,r).Formula for r in range(1,selection.EndRow+1)]\n'
     "assert formulas and all(f.startswith('=') for f in formulas)\n"
     'witness = dict(range=controller.Selection.AbsoluteName, formulas=formulas)\n',
 43: '\n'
     'sheet = controller.ActiveSheet\n'
     'selection = controller.Selection.CellAddress\n'
     'header = sheet.getCellByPosition(selection.Column,selection.Row-1).String\n'
     "assert header.strip().lower() == 'seq no.'\n"
     'witness = dict(cell=controller.Selection.AbsoluteName, header=header, value=controller.Selection.String)\n'
     "assert witness['value'] == ''\n",
 45: '\n'
     'sheet = controller.ActiveSheet\n'
     "assert controller.Selection.AbsoluteName.endswith('.$A$1')\n"
     "assert sheet.getCellRangeByName('A1').String == 'Month'\n"
     "assert sheet.getCellRangeByName('B1').String == 'Total'\n"
     "data = sheet.getCellRangeByName('A1:B7').DataArray\n"
     'assert data[1][1] > 0\n'
     'witness = dict(sheet=sheet.Name, cell=controller.Selection.AbsoluteName, values=data)\n',
 49: '\n'
     'assert controller.CurrentPage == doc.DrawPages.getByIndex(1)\n'
     'shape = controller.Selection.getByIndex(0)\n'
     'cursor = shape.Text.createTextCursor()\n'
     'cursor.gotoEnd(True)\n'
     'assert cursor.CharUnderline == 1\n'
     'witness = dict(slide=2, selected=shape.Text.String, underline=cursor.CharUnderline)\n',
 54: '\n'
     "assert workbook == '/home/user/Desktop/movies.xlsx', workbook\n"
     'sheet = controller.ActiveSheet\n'
     "assert sheet.Name == 'pending_year_cutoff', sheet.Name\n"
     'address = controller.Selection.CellAddress\n'
     'assert (address.Column, address.Row) == (1, 1), address\n'
     "seen = doc.Sheets.getByName('seen_movies')\n"
     "out = doc.Sheets.getByName('unseen_movies')\n"
     'def used(sheet):\n'
     '    cursor = sheet.createCursor()\n'
     '    cursor.gotoEndOfUsedArea(True)\n'
     '    return cursor.getDataArray()\n'
     'seen_rows = used(seen)\n'
     'out_rows = used(out)\n'
     'stage = used(sheet)\n'
     'titles = {row[0].strip().casefold() for row in seen_rows[1:]}\n'
     "with open('/tmp/l4_actual_top30.json') as source:\n"
     "    candidates = [row for row in json.load(source) if row['title'].strip().casefold() not in titles]\n"
     "expected = [(row['title'], str(row['year']), str(row['rating']),\n"
     "             row['description'], str(row['rank'])) for row in candidates]\n"
     'assert out_rows == (seen_rows[0][:4],), out_rows\n'
     "assert stage[0] == out_rows[0] + ('IMDb rank',), stage[0]\n"
     'assert stage[1:] == tuple(expected), stage\n'
     "witness = dict(workbook=workbook, sheet=sheet.Name, selection='B2',\n"
     '               final_output_rows=out_rows, staged_candidates=stage)\n',
 64: '\n'
     'assert controller.CurrentPage == doc.DrawPages.getByIndex(1)\n'
     'witness = dict(slide=2, title=controller.CurrentPage.getByIndex(0).String)\n',
 80: '\n'
     'assert controller.CurrentPage == doc.DrawPages.getByIndex(1)\n'
     'page = controller.CurrentPage\n'
     "title = next(shape for shape in page if 'TitleTextShape' in shape.ShapeType)\n"
     'cursor = title.Text.createTextCursor()\n'
     'cursor.gotoEnd(True)\n'
     "alignment = getattr(cursor.ParaAdjust, 'value', cursor.ParaAdjust)\n"
     "assert alignment in ('RIGHT', 1), alignment\n"
     'witness = dict(slide=2, title=title.Text.String, paragraph_alignment=alignment)\n'}
