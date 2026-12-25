from rest_framework import serializers


class WalletSerializer(serializers.Serializer):
    customerId = serializers.IntegerField()
    balanceCoins = serializers.IntegerField()
    spendableCoins = serializers.IntegerField(help_text='Coins that can be spent right now: what is left in unexpired batches, never more than balanceCoins. Use it, not balanceCoins, to decide whether a redemption is possible.')
    expiredCoins = serializers.IntegerField(help_text='Coins whose batch has already expired but are still counted in balanceCoins until the daily expiry job removes them. They cannot be spent.')
    createdAt = serializers.DateTimeField()
    updatedAt = serializers.DateTimeField()


class WalletResponseSerializer(serializers.Serializer):
    data = WalletSerializer()
