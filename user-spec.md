# Urban-Project-Watcher

Je désire créer un projet de détection de demande du projet urbanistique.

Premièrement il est prévu de détecter uniquement sur la ville de Liège, mais je veux à terme pouvoir ajouter d'autres communes.

## Liège

Dispo sur ici : https://www.liege.be/mes-services/urbanisme/enquetes-publiques/annonces-de-projets

Attention il y a plusieurs pages, il faudra donc gérer la pagination.

## Récolte des données

Il faut pouvoir poller régulièrement le site pour détecter les nouvelles annonces de projets urbanistiques. Les informations à extraire incluent, voici un exemple de ce que l'on peut trouver sur le site de Liège :
Num dossier : 15433 - D

Adresse de travaux : rue de Brumeval 10 à 4020 Jupille

Objet des travaux : rénover et transformer une habitation et placer une véranda

Date de début de la période de réclamation : 22/12/2026

Date de fin de la période de réclamation : 14/01/2026

Il faut aussi stocker la date et l'heure de la détection de l'annonce.

Stocker les données dans une base de données, par exemple SQLite ou PostgreSQL. Choisi au mieux et motive ce choix.

## Affichage des données

Les données récoltées doivent être affichées sur une interface web. L'interface doit permettre de visualiser les annonces de projets urbanistiques, avec la possibilité de filtrer par date, adresse ou objet des travaux. 

2 modes d'affichage sont souhaités : une liste et une carte interactive.

Que ce soit dans la liste ou sur la carte, il doit être possible de cliquer sur une annonce pour voir les détails complets. Avec un mini-carte pour visualiser l'emplacement de l'annonce.

## Alerte

L'interface web doit permettre de configurer des alertes par email pour les nouvelles annonces correspondant à une adresse particulière (aussi vague qu'un nom de rue ou aussi précis qu'une adresse complète). L'utilisateur doit pouvoir s'inscrire pour recevoir ces alertes.

J'aimerais pouvoir recevoir recevoir ces alertes par email mais aussi sur discord ou whatsapp. Explique moi ce qui est possible facilement.

## Livraison

Ce soft doit tourner dans un docker, avec un docker-compose pour lancer le tout facilement. Il faut livrer une image docker prête à l'emploi, avec toutes les dépendances nécessaires pour faire tourner le projet.