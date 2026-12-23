# OSRS-hintahälytys

Ilmainen hintahälytys OSRS:n GE-hinnoille. GitHub ajaa skriptin 5 minuutin välein. Skripti hakee hinnat OSRS Wikin hinta-API:sta (sama RuneLite-data, jota hintasivustot käyttävät) ja lähettää ilmoituksen puhelimeesi ntfy-sovellukseen, kun hinta alittaa tai ylittää rajasi. Lisäksi joka aamu klo 9.07 tulee salkun tilanne.

Ilmoitusta napauttamalla aukeaa esineen hintakäyrä Wikissä.

## Käyttöönotto (noin 10 min)

1. **ntfy puhelimeen.** Asenna ntfy (Play Kauppa tai App Store). Paina +, ja tilaa aihe, jonka nimen keksit itse: esim. `osrs-` ja perään kymmenkunta satunnaista merkkiä. Aihe toimii kuin salasana: jokainen, joka tietää sen, näkee ilmoituksesi. Älä siis käytä repon nimeä, koska julkisen repon nimen näkee kuka tahansa.
2. **Uusi repo GitHubiin.** Julkisessa repossa ajot ovat ilmaisia rajattomasti. Yksityisessä repossa katso kohta *Yksityinen repo*.
3. **Tiedostot repoon.** Tyhjässä repossa ei ole Add file -nappia. Sen tilalla on Quick setup -sivu, jossa on linkit *uploading an existing file* ja *creating a new file*. Voit myös avata osoitteet suoraan (vaihda KÄYTTÄJÄ ja REPO):
   - `github.com/KÄYTTÄJÄ/REPO/upload/main`: valitse `halytys.py` ja `alerts.json` → Commit changes.
   - `github.com/KÄYTTÄJÄ/REPO/new/main`: kirjoita nimeksi **`.github/workflows/halytys.yml`**, liitä `halytys.yml`:n sisältö → Commit changes. GitHub luo kansiot itse.
   - Kun repossa on tiedostoja, Add file -nappi ilmestyy tiedostolistan yläpuolelle.
4. **Salaisuus.** Settings → Secrets and variables → Actions → New repository secret. Nimi `NTFY_TOPIC`, arvo = aiheesi nimi. Jos Settings ei näy puhelimella, valitse selaimen valikosta Työpöytäversio.
5. **Testi.** Actions → OSRS-hintahälytys → Run workflow → `testi`. Puhelimeen tulee viesti, jossa on jokaisen esineen hinta. Jos jokin nimi on väärin, viesti kertoo sen ja ehdottaa oikeaa.

Valmis. Tarkistus pyörii nyt itsestään.

## Rajojen muokkaus

Avaa `alerts.json` GitHubissa ja paina kynää. Yksi esine näyttää tältä:

```json
{"esine": "Horn of Bran", "osto": "204m", "kpl": 1, "alle": ["-15%", "-25%"], "yli": "+35%"}
```

- `alle` / `yli`: yksi raja tai lista. Esim. `"156m"`, `"10.5m"`, `"283"`, `"1.3b"`, tai prosentteina ostohinnasta `"-15%"` / `"+35%"`.
- `osto` ja `kpl` ovat vapaaehtoisia. Niillä viesteihin tulee voitto tai tappio verojen jälkeen (2 %, enintään 5m per esine).
- `verovapaa: true` esineille, joista ei mene GE-veroa (bondit).
- `huom`: oma muistutus, joka näkyy hälytyksessä.
- Pelkkä seuranta ilman positiota: `{"esine": "Twisted bow", "alle": "1.3b"}`

Jos rikot tiedoston (esim. pilkku puuttuu), seuraava ajo epäonnistuu ja GitHub lähettää siitä sähköpostin. Lokissa lukee, millä rivillä vika on.

## Miten hälytys toimii

- Hinnat tulevat Wikin reaaliaikaisesta hinta-API:sta, jossa jokaisella hinnalla on kaupan aikaleima. Se on eri asia kuin Wikin esinesivujen Exchange-hinta, joka on pelin hitaasti päivittyvä ohjehinta.
- Hinta = viimeisimpien instabuy- ja instasell-kauppojen keskiarvo. Viesti näyttää molemmat.
- Hälytys tulee kerran, kun raja ylittyy tai alittuu. Samasta rajasta tulee uusi hälytys vasta, kun hinta on käynyt 2 % rajan toisella puolella. Näin rajan ympärillä heiluva hinta ei spämmää.
- Jos esineen viimeisin kauppa on yli 6 h vanha, viesti varoittaa siitä.
- Jos hintoja ei saada 8 kertaa peräkkäin (noin 2 h), tulee varoitus.
- Hälytysten tila tallentuu tiedostoon `state.json`, jonka GitHub päivittää repoon itse.

## Piikkihälytys

- Jokaisella tarkistuksella skripti katsoo viimeisen 10 tunnin hinnat 5 minuutin tarkkuudella. Jos hinta on käynyt vähintään 5 % yli vuorokauden mediaanin, tulee piikkihälytys.
- Jos esineen hinta heiluu muutenkin paljon, kynnys nousee itsestään, ettei tavallinen heilunta hälytä.
- Jos esineestä on positio ja piikki on yhä päällä, viesti ehdottaa myyntiä heti ja kertoo voiton verojen jälkeen. Jos piikki ehti laskea, viesti ehdottaa myyntitarjousta noin 80 %:n kohdalle piikin noususta, jotta tarjous voi täyttyä seuraavassa piikissä.
- Samasta piikistä tulee yksi hälytys. Uusi tulee aikaisintaan 6 tunnin päästä, ellei piikki kasva vähintään 2 %.
- Esinekohtainen kynnys: `"piikki": "8%"`. Piikit pois: `"piikki": false`.

## Yksityinen repo

Yksityisessä repossa ilmaista aikaa on 2 000 minuuttia kuukaudessa, ja jokainen ajo lasketaan vähintään minuutiksi. Vaihda siksi `halytys.yml`-tiedostossa ensimmäisen `cron`-rivin lainausmerkkien sisältö muotoon `"4,34 * * * *"` (30 min välein).

Julkisessa repossa kuka tahansa näkee `alerts.json`-tiedoston ja ajolokit (hinnat ja voitot). ntfy-aihe pysyy salassa.

## Hyvä tietää

- GitHubin ajastus voi myöhästyä muutamia minuutteja.
- Julkisessa repossa GitHub pysäyttää ajastuksen, jos repossa ei ole tapahtunut mitään 60 päivään. Saat siitä sähköpostin, ja ajastuksen saa takaisin päälle Actions-välilehdeltä.
- Aamun tilanne tulee klo 9.07 talviaikaan ja 10.07 kesäaikaan, koska GitHub käyttää UTC-aikaa.
- Wiki toivoo yhteystietoa hakuihin. Voit lisätä sen: Settings → Secrets and variables → Actions → Variables → `WIKI_UA_CONTACT`, esim. Discord-nimesi.

## Discord ntfy:n sijaan tai lisäksi

Luo Discord-kanavalle webhook (kanavan asetukset → Integraatiot → Webhookit) ja lisää salaisuus `DISCORD_WEBHOOK`, jonka arvo on webhookin osoite.

## Omalla koneella GitHubin sijaan

```sh
export NTFY_TOPIC=oma-salainen-aihe
python3 halytys.py --tila testi       # testi
python3 halytys.py --silmukka 300     # tarkistus 5 min välein, kunnes painat Ctrl+C
python3 halytys.py --tila tilanne     # salkun tilanne
python3 halytys.py --kuiva            # näytä viestit lähettämättä
```

Tarvitset vain Python 3:n. Muita paketteja ei tarvita.

Hinnat: OSRS Wiki, prices.runescape.wiki.
