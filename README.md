# e-PYS IFC/BIM Kontrol Servisi v0.1

n8n'den gelen `.ifc` dosyasını FastAPI + IfcOpenShell ile okuyup JSON döndürür.

## İlk sürüm

- IFC açılabilirlik kontrolü
- IFC schema tespiti
- Proje / site / bina bilgileri
- Kat sayısı ve kat isimleri
- Kolon, kiriş, döşeme, duvar, kapı, pencere, merdiven, çatı, temel, kazık vb. eleman sayıları
- Malzeme listesi
- IFC Quantity Set içinden brüt/net alan arama
- Alan / hacim quantity özeti
- 10 temel BIM ön kontrol kuralı
- API key koruması

## Endpoint'ler

- `GET /health`
- `POST /analyze`

### POST /analyze

Header:

`X-API-Key: <API_KEY>`

Body:

- Content-Type: `multipart/form-data`
- field name: `file`

n8n ayarı:

- Body Content Type = Form-Data
- Type = n8n Binary File
- Name = file
- Input Data Field Name = proje_dosyasi

## Render Environment Variables

- `API_KEY=<uzun-rastgele-bir-deger>`
- `MAX_FILE_MB=100`

`PORT` değerini Render otomatik sağlar.

## Not

Bu MVP sürümünde gerçek geometri tabanlı bounding-box hesaplanmıyor.
`building_height`, kat kotları varsa yaklaşık kot farkından hesaplanır.
