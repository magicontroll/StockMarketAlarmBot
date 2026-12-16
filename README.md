# BIST Teknik Gösterge Telegram Botu

BIST takip listesini günlük kapanışta tarar. Telegram bildirimi teknik sinyal seviyesini, gösterge değerlerini, normal kapanışı, hacmi ve Bollinger orta bandını gösterir.

## Günlük sinyalin kuralları

1. En az beş art arda kapanmış kırmızı Heikin Ashi mumu görülür.
2. Seriden sonra Stoch RSI `%K` çizgisi, iki çizgi de alt bölgedeyken (`≤ 20`) `%D`'yi yukarı keser. Kesişim, beşinci kırmızı mumdan sonraki bir mumda aranır. Seri devam ediyorsa veya serinin son kırmızı mumunun üzerinden en fazla üç mum geçmişse koşul geçerlidir.
3. `%K` daha sonra 20'nin üstüne çıkar ve `%D`'nin üstünde kalırsa o kapanıştaki fiyat ve hacim teyitlerine bakılır. `%K` önce `%D`'nin altına iner veya ona eşitlenirse yeniden yukarı kesişim gerekir. Aynı kırmızı seride bir izleme bildirimi ve en fazla bir teyit bildirimi oluşur.

| Telegram seviyesi | Koşul |
|---|---|
| İzlemeye alındı | Alt bölgede yukarı kesişim görülür. |
| Olumlu teknik sinyal | `%K` alt bölgeden çıkar ve fiyat veya hacim teyidinden biri sağlanır. |
| Güçlü teknik sinyal | `%K` alt bölgeden çıkar ve hem fiyat hem hacim teyidi sağlanır. |

Hacim teyidi, hacmin önceki 20 mumun ortalamasına ulaşmasıdır. Fiyat teyidi, normal kapanışın son 20 normal kapanışın ortalaması olan Bollinger orta bandını aşmasıdır. İki teyit de yoksa izleme bildiriminin ardından ek mesaj oluşmaz. Stoch RSI, `14, 14, 3, 3` ayarlarıyla Heikin Ashi kapanışından hesaplanır. Etiketler bu koşulları özetler ve bir başarı olasılığı ifade etmez.

Tarama güncel günlük mumu İstanbul saatiyle 18.35 itibarıyla değerlendirir. Bu saat, BIST kapanış seansı ve Yahoo Finance'ın bildirdiği 15 dakikalık veri gecikmesi için pay bırakır. Güncel mum yoksa veya veri yetersizse bot o hisse için bildirim üretmez.

[BIST işlem saatleri](https://www.borsaistanbul.com/en/markets/equity-market/trading-hours) · [Yahoo Finance veri gecikmeleri](https://help.yahoo.com/kb/finance/article-exchanges-data-delays-sln2310.html)

## Takip edilen hisseler

Hisseler [symbols.txt](symbols.txt) dosyasinda, her satira bir Yahoo Finance sembolu gelecek sekilde tanimlanir. BIST sembollerinde `.IS` uzantisi kullanilir.

```text
ASELS.IS
TUPRS.IS
ASTOR.IS
BIMAS.IS
KTLEV.IS
```

## GitHub Actions kurulumu

1. Repoyu GitHub'da public veya private olarak olusturun.
2. Repository Settings > Secrets and variables > Actions yolundan su iki repository secret'i ekleyin:
   - `TELEGRAM_TOKEN`: BotFather token'i
   - `TELEGRAM_CHAT_ID`: Bildirim gonderilecek sohbet ID'si
3. Actions sekmesinde **BIST Heikin Ashi Bot → Run workflow** yolunu açın. **Check Telegram connection and run unit tests** seçeneği birim testlerini çalıştırır ve hedef sohbeti mesaj göndermeden doğrular.

### Zamanlama ve yedek tarama

Hafta içi İstanbul saatiyle 18.28'de kurulum ve testler başlar. Hazırlık erken biterse 18.35'e kadar beklenir. 18.35'te ayrıca normal zamanlayıcı, 18.45'te yedek zamanlayıcı tetiklenir. Tüm taramalar sırayla çalışır. Başarılı bir günlük kayıt varsa sonraki otomatik denemeler veri çekmeden çıkar. GitHub kuyruğu gecikebilir. Gece yarısını geçip ertesi sabaha sarkan otomatik çalışma hata olarak kaydedilir. Elle canlı tarama için `main` dalında bağlantı kontrolünü işaretlemeden çalıştırın.

GitHub zamanlayıcısından bağımsız bir yedek tetikleyici 18.45'te günlük kaydı kontrol edebilir. Tarama tamamlanmadıysa yalnızca `bist-state` dalındaki `backup.txt` dosyasına o günün ISO tarihini yazar. Commit mesajı tam olarak `BIST backup YYYY-MM-DD` olmalıdır. Bot İstanbul'da aynı gün 18.45'ten sonra bu isteği kabul eder ve güncel `main` kodunu çalıştırır. Bu yol da çalışan bir GitHub Actions hizmeti gerektirir. Durum dalındaki iş akışı dosyası tetikleyiciyi tanımlar. Tetikleme kuralları ileride değişirse bu dosyayı da güncelleyin.

### Tekrarlanan mesajların önlenmesi

Kurulumda `bist-state` dalını bu iş akışını içeren sürümden bir kez oluşturun. Bu dalı silmeyin veya sıfırlamayın. Tarama işi geçici GitHub yetkisiyle `sessions/YYYY-MM-DD.json` dosyasını günceller. Her gün için tek hedef sohbet varsayılır. Sembol ve sinyal seviyesi birlikte özetlenir. Token, sohbet kimliği ve mesaj metni kayda yazılmaz. Durum dalındaki dosyalar deponun görünürlüğünü paylaşır. `BIST ledger test` mesajıyla `backup.txt` dosyasını güncellemek Telegram'a bağlanmadan ayrı bir test kaydını yazıp okur.

Gönderim öncesi `pending`, Telegram onayından sonra `sent` kaydedilir. Açıkça reddedilen istekler yeniden denenebilir. Bağlantı kesilirse veya onay kaydedilemezse otomatik tekrar engellenir. Bu durumda önce Telegram'ı ve çalışma kaydını kontrol edin. Teslimi doğruladıysanız ilgili `pending` değerini `sent` yapın. Mesajın kesinlikle ulaşmadığını doğruladıysanız yalnızca ilgili anahtarı silin. Aynı gün gerekirse elle yeniden çalıştırın. Anahtar, büyük harfli tam sembol, `|` ve seviye adının (`WATCH`, `POSITIVE`, `STRONG`) SHA-256 özetidir. Belirsiz bir teslimi yeniden denemek çift mesaj oluşturabilir.

Yerel çalıştırmada `.bist.sqlite3` dosyası kullanılır. Bu kayıt GitHub ile paylaşılmaz. Otomatik bot çalışırken yerel denemeler için `--dry-run` kullanın.

Bot geçici veri kesintisinde veya güncel kapanış eksikse 5 ve 15 saniye bekleyerek iki kez daha dener. İlgili sembol için veri hâlâ eksikse diğer semboller taranır ve çalışma hata ile biter. Yeniden çalıştırmadan önce hangi bildirimlerin gönderildiğini kontrol edin. Telegram gönderiminde zaman aşımı yaşanırsa teslim durumu belirsiz kalır.

Tam gün tatilleri [Borsa İstanbul takviminden](https://borsaistanbul.com/resmi-tatil-gunleri) kontrol edin. Sabit tatiller ve 2026 yılının değişken tatilleri tanımlı. Yarım günlerde tarama saati 18.35 olarak kalır. Yeni yılın değişken tatillerini `bot.py` içindeki `MOVING_CLOSURES` tablosuna ekleyin. Takvim eksiği varsa bot uyarı yazar ve güncel kapanışı kontrol eder.

## Yerelde çalıştırma

Python 3.11 veya daha yeni bir sürüm kullanın.

PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python bot.py --dry-run
.\.venv\Scripts\python bot.py --compare
.\.venv\Scripts\python -m unittest -v
```

`--dry-run`, günlük sinyal oluştuğunda mesajı terminalde gösterir. `--compare`, son iki yıllık veride üç bildirim seviyesini ayrı ayrı ölçer. Referans olarak eski kırmızı mum kuralını ve fiyat ya da hacim koşulu eklenmeden görülen alt bölge çıkışlarını da gösterir. Rapor, sinyalden sonraki normal açılıştan beşinci seans kapanışına kadar olan ortalama fiyat değişimini, masraflar hariç gösterir. Sonraki beş mumu bulunmayan sinyaller olay sayısında görünür ve fiyat değişimi hesabının dışında kalır. İki komut da Telegram'a mesaj göndermeden çalışır.

Telegram üzerinden günlük gösterge bildirimi almak için:

```powershell
$env:TELEGRAM_TOKEN="BOT_TOKENINIZ"
$env:TELEGRAM_CHAT_ID="CHAT_IDINIZ"
.\.venv\Scripts\python bot.py
```

Telegram token veya chat ID'sini kaynak koda, `symbols.txt` dosyasina, issue'lara ya da commit mesajlarina yazmayin. Token sizarsa BotFather'dan yenileyin ve eski token'i iptal edin.

## Lisans

Bu depo icin henuz bir lisans secilmemistir. Kodu public olarak paylasmadan once uygun bir lisans ekleyin veya tum haklari sakli tutun.
