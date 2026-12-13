# Практически преглед на Looking for Teammates

## Стартиране

От папката с `manage.py` изпълни

```powershell
python manage.py run_teammates_demo
```

Въведи нова временна парола от поне 12 знака само за този преглед. При въвеждане символите са скрити.
Отвори [локалния вход](http://127.0.0.1:8766/login/?next=/teammates/). Копирай потребителското име от конзолата до съответния етикет. Имената се променят при всяко стартиране. Ако портът е зает, добави `--port 8767` и използвай адреса от конзолата.

| Етикет в конзолата | За какво да го използваш |
| --- | --- |
| Demo Player 01 | Основен акаунт с 10 игри, 6 собствени обяви и 8 записа в My Teams |
| Demo Organizer | Управлява останалите 40 обяви и получава заявки, включително за First Shift |
| Demo Moderator | Модерация и административни права само в демонстрацията |
| Demo Observer | Има само Quiet Folio в библиотеката и започва без съответстващи отбори |

Останалите 56 синтетични акаунта са без използваема парола. За едновременно разглеждане използвай отделни браузърни профили или обикновен и инкогнито прозорец. Не въвеждай лични данни. Сървърът работи локално с временна SQLite база и локални изображения. Спри го с Ctrl+C. При нормално спиране базата и кориците се премахват. Ново стартиране възстановява началните примери. Не е необходима отделна команда за миграции.

## Първи преглед с Demo Player 01

1. В **Discover Teams** има 38 обяви. При скролване се зареждат до 12 наведнъж. Включи **Show only teams with open places** за 35 резултата. Изчисти филтрите и напиши `First Shift` за отбор само с организатор и две места за Builder. Сравни със `Skyline Cup Squad` с 11 заети от 12 места и с пълния `Docking Practice`. Потърси `NoSuchDemoGame` за празен резултат.
2. От **My Library** отвори **Teams for My Games**. Има 10 обяви за 8 игри. Star Foundry и Tideglass Arena имат по две обяви. Отвори заглавието Star Foundry за **Related Demo Teams** в Game Details. В **Communities** сравни [Sofia](http://127.0.0.1:8766/communities/c/sofia/) с три видими карти и четири резултата при отваряне на всички, и [Pleven](http://127.0.0.1:8766/communities/c/pleven/) без обяви.
3. Провери **Playstyle Fit** по таблицата по-долу, преди да променяш състава на отборите.
4. В **My Teams** прегледай Waiting for a reply (Crater Line Crew и Lighthouse Network), On a team (Trail of the Valley и Final Light) и Past activity. Историята съдържа отказ, оттегляне, напускане и приключило участие след архивиране.
5. В **My Listings** Greenhouse Keepers и Corner Notes са отворени. Open Plan Studio чака преглед, Rhythm Break се нуждае от промени, Hilltop Couriers е затворена, а Snow Circuit е архивирана.

## Проверка на навигацията

1. В **Advanced filters** избери поне едно свободно място. Промени сортирането и скролвай до **All teams loaded**. Отвори отбор чрез корицата и се върни с **Back to Discover Teams**. Повтори през заглавието и бутона Back на браузъра. Провери филтрите, разгънатия панел и позицията.
2. В **Teams for My Games** отвори **Find a role** и потърси Builder. След избора търсенето остава видимо. Използвай **Clear role**, за да премахнеш ролята. При изключен JavaScript използвай **Apply filters** и връзките за странициране.
3. В **Edit Team** промени заглавието и опитай да напуснеш. Откажи напускането и върни първоначалното заглавие. Вече можеш да излезеш без предупреждение. Браузърът определя текста на диалога. Чернова не се записва.

## Примери за Playstyle Fit

Потърси обявата и отвори **Playstyle Fit** в детайлите. Използвай **Find a role** под третия въпрос дори когато ролята вече е заета. Филтърът за свободни места в Discover Teams може да скрие такива обяви. Избери **Check fit**. Между примерите изчисти предишните отговори.

| Отбор | Как играеш | Сесия | Роля | Цел | Очакван резултат |
| --- | --- | --- | --- | --- | --- |
| First Shift | Planning and strategy | Co-op | Builder | Training | Great fit |
| First Shift | Casual games for fun | Co-op | Builder | Training | Good fit |
| First Shift | Casual games for fun | Multiplayer | Builder | Exploration | Some things in common |
| First Shift | Casual games for fun | Multiplayer | Driver | Exploration | Different preferences |
| First Shift | Planning and strategy | No preference | No preference | Training | Tell us a little more |
| Crater Line Crew | At a relaxed pace | Multiplayer | Driver | Training | Great fit, едно свободно място за Driver |
| The Glassbound | Working together | Co-op | Healer | Campaign Progression | Great fit, Healer е заета, има други места |
| Docking Practice | Learning as I play | Co-op | Pilot | Training | Great fit, Pilot е заета и отборът е пълен |

Четири отговора **No preference** също дават **Tell us a little more**. При изрично избрана игра списъкът показва само съответстващи обяви. Проверката на Moon Circuit срещу First Shift от Star Foundry се изпълнява директно през [алгоритъма](teammate-fit.md) и връща No Fit. Резултатът описва предпочитанията спрямо конфигурацията. Наличността на места се проверява отделно.

## Създаване и редакция

1. В **Create Team** избери Tideglass Arena, попълни заглавие и описание и избери Training. Прегледай предложението за MOBA и Multiplayer. Върни се и сравни с Ranked Practice. Чрез **Review suggested setup** можеш да откажеш замяната или да потвърдиш с **Apply suggestion**.
2. Промени роля и брой места, провери **Advanced settings** и **Team Preview**. Предложенията за роли и размери са примери. След **Submit for review** обявата остава за преглед.
3. Сравни Star Foundry (стратегия без известен режим), Uncharted Signal (общ шаблон без метаданни) и Quiet Folio (Puzzle с данни само за самостоятелна игра). И трите оставят режима без автоматично предложение. При Quiet Folio редакторът допуска ръчен демонстрационен състав, който не удостоверява поддръжка на multiplayer.
4. От **My Listings** редактирай Greenhouse Keepers. Приложи предложението и провери, че се запазват местата за Farmer, Gatherer и Crafter. Опит за премахване на заетия Farmer се отказва. Излез без успешен запис, за да запазиш чакащите заявки. Успешна редакция изпраща обявата за повторен преглед и отменя старите чакащи заявки.

## Участие и модерация

1. В Greenhouse Keepers има 4 заети от 6 места, включително организатора. Две заявки чакат за един Hunter и още една за Gatherer. Приеми една за Hunter и провери, че мястото вече е заето. Чакащите заявки не го резервират.
2. С Demo Player 01 заяви Builder в First Shift. С Demo Organizer отвори обявата от My Listings и приеми заявката. Върни се в My Teams с основния акаунт и напусни отбора. За оттегляне използвай все още чакащата заявка в Lighthouse Network.
3. С Demo Moderator отвори [обявите](http://127.0.0.1:8766/admin/games/teamlisting/) и филтрирай по Pending. Одобри Open Plan Studio и провери видимостта с основния акаунт.
4. В [сигналите](http://127.0.0.1:8766/admin/games/teamreport/) Mirror Maze чака решение за текущата версия. Museum Clues е затворена след подаването на сигнала и старата версия е защитена от потвърждаване. Сигналът за Beetle Escort е отхвърлен, а този за Spiral Sprint е потвърден и обявата е скрита.
5. С Demo Observer отвори Teams for My Games и използвай връзката към всички отбори от празния резултат.
