# İETT Home Assistant entegrasyonu gizlilik politikası ve KVKK aydınlatma metni

**Son güncelleme:** 20 Aralık 2026  
**Kapsam:** pcislocked iett-hacs açık kaynak entegrasyonu ve Lovelace kartı

Bu metin, iett-hacs'ın bağımsız Home Assistant kurulumunda veriyi nasıl işlediğini açıklar. Entegrasyon resmi İETT uygulaması değildir ve çalışmak için `iett-middle` ya da `iett.pcislocked.net` hizmetine ihtiyaç duymaz. Metin genel bilgilendirmedir, hukuki danışmanlık veya resmi KVKK/GDPR uygunluk sertifikası değildir.

## 1. Sorumluluk ve iletişim

Kendi Home Assistant kurulumunuzda yerel olarak tutulan verilerin yöneticisi ve kontrolü Home Assistant yöneticisine aittir. pcislocked, bu self-hosted kurulumdaki yerel Recorder, yedek veya yapılandırma verilerinin veri sorumlusu değildir. İETT, İBB, Mobiett ve diğer upstream uçlar kendi sistemlerindeki erişim kayıtları bakımından bağımsız veri sorumlusu olabilir. Entegrasyon kodu veya dokümanı hakkında gizlilik soruları için [legal@pcislocked.net](mailto:legal@pcislocked.net) adresine yazabilirsiniz. Bu adres geliştirici/hukuki iletişimidir, Home Assistant yöneticisinin iletişim adresi değildir.

## 2. Bağlantı mimarisi

Entegrasyon Home Assistant makinesinden İETT SOAP, NTCAPI, İBB TKM ve ilgili resmi transit uçlarına doğrudan bağlanabilir. `iett-middle` barındırma API'sine varsayılan bir bağlantı yapmaz. Bu upstream kuruluşlar istekleri kendi IP, zaman, istemci ve güvenlik politikalarına göre kaydedebilir.

## 3. Home Assistant içinde tutulan veriler

- Yapılandırma girdileri, seçilen durak/hat/araçlar ve entegrasyon seçenekleri Home Assistant'ın kendi kayıt alanında tutulabilir.
- Canlı filo, durak ve tarife yanıtları entegrasyonun Python belleğinde geçici önbelleklenir. İett-hacs pcislocked.net'e telemetri göndermez.
- Home Assistant Recorder'a hangi sensörlerin yazılacağı ve ne kadar tutulacağı Home Assistant yöneticisinin ayarlarına bağlıdır.
- Home Zone veya yapılandırılan özel koordinatlar, mesafe hesabı yapılması için yerel Home Assistant makinesinde kullanılabilir. Bu koordinatlar pcislocked'a gönderilmez.
- Lovelace kartı Home Assistant WebSocket API'si üzerinden çalışır. `<iett-card>` doğrudan harita karo isteği yapmaz. Home Assistant arayüzü veya başka bir kart harita kullanırsa o sağlayıcının politikası geçerli olur.

## 4. Toplama yöntemi ve amaç

İstekler, entegrasyonun yapılandırılmış yenileme döngüsü, kart sorgusu veya kullanıcı tarafından çağrılan `iett.refresh_fleet` eylemi sonucunda oluşturulur. Durak, hat, araç kodları, sorgu zamanı ve yanıt hataları Home Assistant makinesinin ağ/günlük kayıtlarında görünebilir. Bunlar canlı transit verisini göstermek, hataları teşhis etmek ve upstream kaynakların sınırlarını korumak için kullanılır. Entegrasyon hesap, reklam profili, analitik izleme veya pcislocked kullanıcı kimliği oluşturmaz.

## 5. Saklama ve silme

Geçici önbellek RAM'de tutulur ve entegrasyon yeniden başlatıldığında kaybolabilir. Kalıcı yapılandırma, Recorder geçmişi ve yedeklerin saklanması Home Assistant yöneticisinin ayarlarına bağlıdır. Entegrasyonu kaldırarak yapılandırma girdilerini, Home Assistant araçlarıyla Recorder geçmişini ve yedekleri silebilirsiniz. Upstream servislerin kendi log saklama süreleri bu kurulumun kontrolünde değildir.

## 6. Paylaşım ve yurt dışı aktarımı

İett-hacs normal çalışmada pcislocked'a veri aktarmaz. Veriler, yalnızca seçtiğiniz upstream transit kaynaklarına istek yanıtı üretmek için gönderilir. Upstream sağlayıcılar Türkiye veya AEA dışında çalışabilir ve kendi aktarım güvencelerini belirler. Bir destek e-postası gönderirseniz, o iletişimde paylaştığınız veriler legal@pcislocked.net hesabına ulaşabilir.

## 7. Çocuklar, güvenlik ve otomatik karar verme

Entegrasyon çocuklara yönelik hesap veya profil hizmeti değildir ve bilerek çocuklardan veri istemez. Home Assistant yöneticisi güvenli ağ erişimi, sırların saklanması ve yedeklerin korunmasından sorumludur. Entegrasyon kullanıcılar hakkında hukuki veya benzer önemli sonuç doğuran otomatik karar vermez.

## 8. KVKK ve GDPR hakları

KVKK veya GDPR haklarınız, verinin hangi sistemde tutulduğuna göre değişir. Home Assistant Recorder ve yerel yapılandırma için başvuru Home Assistant kurulum yöneticisine yöneltilmelidir. İETT, İBB, Mobiett veya başka upstream hizmetlerin kendi kayıtları için ilgili sağlayıcıya başvurmanız gerekir. Kod, doküman veya pcislocked'ın doğrudan aldığı destek e-postası hakkında başvuru için legal@pcislocked.net adresine yazabilirsiniz. Uygulanabildiği ölçüde erişim, düzeltme, silme, kısıtlama, itiraz, taşınabilirlik ve rızayı geri çekme hakları değerlendirilir.

## 9. Değişiklikler

Entegrasyonun bağlantı mimarisi veya mevzuat değiştiğinde bu metin güncellenir. Üstteki tarih, önemli değişikliklerde yenilenir.
