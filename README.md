# Cricket Ball Speed: Radar Gun Reader

Delivery video mein jo handheld radar gun ki LCD dikhti hai, uski speed OCR se padhi jaati hai.
**Speed exactly wahi hai jo gun dikhati hai.** Koi camera-based estimate nahi hota.

## Kya milta hai
- Website: video upload, live camera (record karke radar padhna), App Videos table
- Mobile app API (`/api/app`), API key ke saath
- Har delivery ke liye: speed panel wali final video, Excel report, JSON report, aur gun ka frame (LCD marked)

## Radar reader (`radar_gun_package/radar_gun/reader.py`)
1. Frames har ~0.2 s par sample hote hain, naye pehle. RapidOCR (offline) text dhoondta hai.
2. LCD ke digits seven-segment decoder se padhe jaate hain. Decoder ki value OCR se upar hai.
3. Number tabhi maana jaata hai jab KPH/MPH label ho ya LCD ka background pale aur even ho.
4. Gun purani delivery ki speed dikhata rehta hai, isliye sirf latest ~2.5 s ki readings vote karti hain.
5. Winner confirm na ho to status `UNCERTAIN` aata hai aur koi speed nahi di jaati. Galat speed, speed na dene se zyada kharab hai.

CLI: `python -m radar_gun video1.mp4 [video2.mov ...] [--output-dir DIR]`

## Code ka map
| File | Kaam |
|---|---|
| `main.py` | FastAPI server start karta hai |
| `backend/app.py` | Website endpoints (`/api/video/*`), health |
| `backend/app_api.py` | Mobile app API: `/api/app/analyze`, `/result/{id}`, `/video/{id}`, `/artifact/...` |
| `backend/app_admin.py` | Admin: videos ki list, signed file links |
| `backend/video_service.py` | Website ka background analysis |
| `backend/storage_paths.py` | `Ball_N` naming, player folders |
| `v5_adapter.py` | Pipeline: orientation theek karna, radar padhna, output banana (naam purana hai, mobile app isi par depend karti hai) |
| `final_video.py`, `excel_report.py` | Final video aur Excel |
| `frontend/` | Website (`index.html`, `static/app.js`, `live.js`, `app-videos.html`) |

## Chalana
```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python main.py server --port 8000
```
- UI: `http://localhost:8000`
- API docs: `http://localhost:8000/docs`
- Health: `http://localhost:8000/health`

ffmpeg/ffprobe PATH mein ho to video orientation aur H.264 conversion behtar chalte hain.

## Tests
```bash
pytest tests radar_gun_package/radar_gun/tests
```

## Deployment
DigitalOcean (Droplet / Docker Compose): [DEPLOYMENT.md](DEPLOYMENT.md)
