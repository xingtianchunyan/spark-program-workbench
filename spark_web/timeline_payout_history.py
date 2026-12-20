"""Read-only payout evidence from public Nervos Talk posts, checked 2026-12-20.

Each entry cites a report or decision at /t/{topic_id}/{floor}. Payment
references prefer its funding section, falling back to the original notice.
Digests bind the author and normalized post text, as in tracking_funding.
The quantities are individual CKB mainnet outputs (including USDI) or
Ethereum transfer logs. No totals, wallet addresses or private notes.
A recipient or payer reference binds the address evidence for each payment.

match indicates a published recipient match. Otherwise the public report
and project sender identify the transfer, not the beneficiary. indirect
marks a receipt traced one step from a miscited transaction: the funding
input for Sail, the recipient's later spend for Builder Lab.
"""

REPORTS = {
    "10045": {
        "status": "Completion", "topic_id": "10045", "floor": 27, "kind": "结项报告",
        "digest": "1cd8870919b5955bdfaa314f3faa3703292326c464c2485459ac5d8266bafa2b",
        "payments": [
            {
                "tx_hash": "0x8190711c80f318fa9316b0cc8cc883b75f2c433a3b6d2145f30c814d880e7b54",
                "chain": "ckb", "unit": "CKB", "value": "132890",
                "block": 18878278, "index": 0, "match": True,
                "topic_id": "10045", "floor": 27,
                "digest": "1cd8870919b5955bdfaa314f3faa3703292326c464c2485459ac5d8266bafa2b",
                "recipient": {
                    "topic_id": "10045", "floor": 10,
                    "digest": "dce2e9da267fe56e69dcd68e1aabb3ea455ae57fba1cf647b6ed6d4519f5e642",
                },
            },
            {
                "tx_hash": "0x924dad366fd5e989b4907940960a0c6c7458e0d656f845f33e4367f649138fb7",
                "chain": "ckb", "unit": "CKB", "value": "531562",
                "block": 19180384, "index": 0, "match": True,
                "topic_id": "10045", "floor": 27,
                "digest": "1cd8870919b5955bdfaa314f3faa3703292326c464c2485459ac5d8266bafa2b",
                "recipient": {
                    "topic_id": "10045", "floor": 22,
                    "digest": "7326f65edf34472d8008ab72140d0696adc3ef4062b8d031eb05803bebeb1017",
                },
            },
        ],
    },
    "9700": {
        "status": "Completion", "topic_id": "9700", "floor": 13, "kind": "结项报告",
        "digest": "5ab9c1ae666f7fe023961341486cb6143ec32739faa53fd20ed3309cd90c095b",
        "payments": [
            {
                "tx_hash": "0x8575de5e820ff57496f38228130060fcd2d7a41a975b016720e8ffb8458d8c62",
                "chain": "ckb", "unit": "CKB", "value": "161960",
                "block": 17933183, "index": 0, "match": False,
                "topic_id": "9700", "floor": 13,
                "digest": "5ab9c1ae666f7fe023961341486cb6143ec32739faa53fd20ed3309cd90c095b",
                "payer": {
                    "topic_id": "9699", "floor": 1,
                    "digest": "47912ee9e753570d69322ee4f07c76b6aed087ccb51dfba5295760bfa058b427",
                },
            },
            {
                "tx_hash": "0xdbd2e18f1105e7f281fa28752fd175d44230d9453f87f285c085a3989d159793",
                "chain": "ckb", "unit": "CKB", "value": "242940",
                "block": 18200713, "index": 0, "match": False,
                "topic_id": "9700", "floor": 13,
                "digest": "5ab9c1ae666f7fe023961341486cb6143ec32739faa53fd20ed3309cd90c095b",
                "payer": {
                    "topic_id": "9699", "floor": 1,
                    "digest": "47912ee9e753570d69322ee4f07c76b6aed087ccb51dfba5295760bfa058b427",
                },
            },
            {
                "tx_hash": "0xdd3b6c2bd537fa0970a81720bd92c18f895e9a619262c5461a543a7cb7dcfbbd",
                "chain": "ckb", "unit": "CKB", "value": "242940",
                "block": 18537375, "index": 0, "match": False,
                "topic_id": "9700", "floor": 13,
                "digest": "5ab9c1ae666f7fe023961341486cb6143ec32739faa53fd20ed3309cd90c095b",
                "payer": {
                    "topic_id": "9699", "floor": 1,
                    "digest": "47912ee9e753570d69322ee4f07c76b6aed087ccb51dfba5295760bfa058b427",
                },
            },
            {
                "tx_hash": "0x2657f204cadd1c4f55e71bb816a4d8a9bed2a1365eacb2198d8e6a486b3d38b4",
                "chain": "ckb", "unit": "CKB", "value": "161960",
                "block": 18746129, "index": 0, "match": False,
                "topic_id": "9700", "floor": 13,
                "digest": "5ab9c1ae666f7fe023961341486cb6143ec32739faa53fd20ed3309cd90c095b",
                "payer": {
                    "topic_id": "9699", "floor": 1,
                    "digest": "47912ee9e753570d69322ee4f07c76b6aed087ccb51dfba5295760bfa058b427",
                },
            },
        ],
    },
    "8873": {
        "status": "Completion", "topic_id": "8873", "floor": 1, "kind": "结项报告",
        "digest": "f59aec62f17aa35696ac3cde8a36f5f194bccc75576d252ecf79f001cf12b080",
        "payments": [
            {
                "tx_hash": "0xb1d9278333ee22f56f9a7e3edd20739b5aa58e932b18cdc774212c05e207e568",
                "chain": "ckb", "unit": "CKB", "value": "26415",
                "block": 16190634, "index": 0, "match": False,
                "topic_id": "8873", "floor": 1,
                "digest": "f59aec62f17aa35696ac3cde8a36f5f194bccc75576d252ecf79f001cf12b080",
                "payer": {
                    "topic_id": "8775", "floor": 1,
                    "digest": "021b81b959fa778e6612e1f6d331eb43c9a5c1d624f7dedc920fbdd9a000968b",
                },
            },
            {
                "tx_hash": "0x31ed73e45bf83fc9a92127279f61f660ba773baef373aad7558f69e0e3dd359e",
                "chain": "ckb", "unit": "CKB", "value": "103860",
                "block": 16864408, "index": 0, "match": False,
                "topic_id": "8873", "floor": 1,
                "digest": "f59aec62f17aa35696ac3cde8a36f5f194bccc75576d252ecf79f001cf12b080",
                "payer": {
                    "topic_id": "8775", "floor": 1,
                    "digest": "021b81b959fa778e6612e1f6d331eb43c9a5c1d624f7dedc920fbdd9a000968b",
                },
            },
        ],
    },
    "9844": {
        "status": "Completion", "topic_id": "9844", "floor": 1, "kind": "结项报告",
        "digest": "1b9cfed1b74b9c8116e2a401357a95f1294247ca5e6cb2ee42b398a915fe0484",
        "payments": [
            {
                "tx_hash": "0x363fcadcb5c0afbdfd1dda03720be886999806572739a3eb4a9f2c7d547d34f6",
                "chain": "ckb", "unit": "CKB", "value": "35453",
                "block": 17495879, "index": 0, "match": False,
                "topic_id": "9844", "floor": 1,
                "digest": "1b9cfed1b74b9c8116e2a401357a95f1294247ca5e6cb2ee42b398a915fe0484",
                "payer": {
                    "topic_id": "9582", "floor": 1,
                    "digest": "daab6308e872b2c291e42787e16edd86001a6443a6d2a475a920a46373b8361f",
                },
            },
            {
                "tx_hash": "0xeadc29f0df149ce0d4354060a3cfce5cfe577654a6df7f3e6ca2dfba638063a3",
                "chain": "ckb", "unit": "CKB", "value": "141812",
                "block": 18374460, "index": 0, "match": False,
                "topic_id": "9844", "floor": 1,
                "digest": "1b9cfed1b74b9c8116e2a401357a95f1294247ca5e6cb2ee42b398a915fe0484",
                "payer": {
                    "topic_id": "9582", "floor": 1,
                    "digest": "daab6308e872b2c291e42787e16edd86001a6443a6d2a475a920a46373b8361f",
                },
            },
        ],
    },
    "9726": {
        "status": "Completion", "topic_id": "9726", "floor": 1, "kind": "结项报告",
        "digest": "b5088b3af1bc34f443ec01d05f0ceed577bca59968d989a9e9395f1e6d608b70",
        "payments": [
            {
                "tx_hash": "0xce03153c48bf4ba1550a9cf849b0d779ec331d2118ccfac7fac9cdb71799f82a",
                "chain": "ckb", "unit": "CKB", "value": "29629",
                "block": 17113290, "index": 0, "match": False,
                "topic_id": "9726", "floor": 1,
                "digest": "b5088b3af1bc34f443ec01d05f0ceed577bca59968d989a9e9395f1e6d608b70",
                "payer": {
                    "topic_id": "8954", "floor": 1,
                    "digest": "8cdd33460834756e5342508bc0ad6e22d64db9cf72f9bdaec79c539d6cdbbeee",
                },
            },
            {
                "tx_hash": "0x217d2fa8c80fbc9610afa928edaff75e84dfcd85abb6a533ca7aae2aa5fad0c5",
                "chain": "ckb", "unit": "USDI", "value": "72",
                "block": 17113310, "index": 0, "match": False,
                "topic_id": "9726", "floor": 1,
                "digest": "b5088b3af1bc34f443ec01d05f0ceed577bca59968d989a9e9395f1e6d608b70",
                "payer": {
                    "topic_id": "8954", "floor": 1,
                    "digest": "8cdd33460834756e5342508bc0ad6e22d64db9cf72f9bdaec79c539d6cdbbeee",
                },
            },
            {
                "tx_hash": "0x97e1e9c3169d424eae28f68bcee8f574454ad8e26f32a55aa464a2188f9de662",
                "chain": "ckb", "unit": "CKB", "value": "54321",
                "block": 18046984, "index": 0, "match": False,
                "topic_id": "9726", "floor": 1,
                "digest": "b5088b3af1bc34f443ec01d05f0ceed577bca59968d989a9e9395f1e6d608b70",
                "payer": {
                    "topic_id": "8954", "floor": 1,
                    "digest": "8cdd33460834756e5342508bc0ad6e22d64db9cf72f9bdaec79c539d6cdbbeee",
                },
            },
            {
                "tx_hash": "0x6206cce7726772d3d54f894f89d3c08da3c7729a4f557e3d77a3707e4c26dcca",
                "chain": "ckb", "unit": "USDI", "value": "132",
                "block": 18046998, "index": 0, "match": False,
                "topic_id": "9726", "floor": 1,
                "digest": "b5088b3af1bc34f443ec01d05f0ceed577bca59968d989a9e9395f1e6d608b70",
                "payer": {
                    "topic_id": "8954", "floor": 1,
                    "digest": "8cdd33460834756e5342508bc0ad6e22d64db9cf72f9bdaec79c539d6cdbbeee",
                },
            },
        ],
    },
    "9725": {
        "status": "Completion", "topic_id": "9725", "floor": 1, "kind": "结项报告",
        "digest": "3f6b40e117405fc0de4a5bbc7b35f862fd0cf081ce3233ed2a993c899e9605a5",
        "payments": [
            {
                "tx_hash": "0x671ec202d5cb2e1d9b309fb5d059481a5ffce23a126b760b3ea078d7013473e1",
                "chain": "ckb", "unit": "CKB", "value": "17204",
                "block": 17113259, "index": 0, "match": False,
                "topic_id": "9725", "floor": 1,
                "digest": "3f6b40e117405fc0de4a5bbc7b35f862fd0cf081ce3233ed2a993c899e9605a5",
                "payer": {
                    "topic_id": "8952", "floor": 1,
                    "digest": "3a321ce4bd3b90bd4937e9b371d7fe3990b51295ba33fa2f7cbec1a725235b9e",
                },
            },
            {
                "tx_hash": "0x0621fa7bc8df5fd5f00a8c087fa72df118f168f7cac77658dc6df0b4d073490f",
                "chain": "ckb", "unit": "USDI", "value": "80",
                "block": 17113271, "index": 0, "match": False,
                "topic_id": "9725", "floor": 1,
                "digest": "3f6b40e117405fc0de4a5bbc7b35f862fd0cf081ce3233ed2a993c899e9605a5",
                "payer": {
                    "topic_id": "8952", "floor": 1,
                    "digest": "3a321ce4bd3b90bd4937e9b371d7fe3990b51295ba33fa2f7cbec1a725235b9e",
                },
            },
            {
                "tx_hash": "0xe9c182163fa05609a5537f069e59efef4572b92e7e9b55b9d4974777636646a8",
                "chain": "ckb", "unit": "CKB", "value": "43011",
                "block": 17691767, "index": 0, "match": False,
                "topic_id": "9725", "floor": 1,
                "digest": "3f6b40e117405fc0de4a5bbc7b35f862fd0cf081ce3233ed2a993c899e9605a5",
                "payer": {
                    "topic_id": "8952", "floor": 1,
                    "digest": "3a321ce4bd3b90bd4937e9b371d7fe3990b51295ba33fa2f7cbec1a725235b9e",
                },
            },
            {
                "tx_hash": "0x8ab68a0c4730a515af0310b5c334b48910a966e33818da2c9a9396641bd5050b",
                "chain": "ckb", "unit": "USDI", "value": "200",
                "block": 17691777, "index": 0, "match": False,
                "topic_id": "9725", "floor": 1,
                "digest": "3f6b40e117405fc0de4a5bbc7b35f862fd0cf081ce3233ed2a993c899e9605a5",
                "payer": {
                    "topic_id": "8952", "floor": 1,
                    "digest": "3a321ce4bd3b90bd4937e9b371d7fe3990b51295ba33fa2f7cbec1a725235b9e",
                },
            },
            {
                "tx_hash": "0x69d4105b816bf8a9c92ba8c282cf6079eb13d409fbdf4a2151d535074d619c74",
                "chain": "ckb", "unit": "CKB", "value": "25806",
                "block": 18046763, "index": 0, "match": False,
                "topic_id": "9725", "floor": 1,
                "digest": "3f6b40e117405fc0de4a5bbc7b35f862fd0cf081ce3233ed2a993c899e9605a5",
                "payer": {
                    "topic_id": "8952", "floor": 1,
                    "digest": "3a321ce4bd3b90bd4937e9b371d7fe3990b51295ba33fa2f7cbec1a725235b9e",
                },
            },
            {
                "tx_hash": "0xc56342fcf22e733441a79f0e6bc57600ac7a5dd9c77f16cbcea1125c46467c7e",
                "chain": "ckb", "unit": "USDI", "value": "120",
                "block": 18046782, "index": 0, "match": False,
                "topic_id": "9725", "floor": 1,
                "digest": "3f6b40e117405fc0de4a5bbc7b35f862fd0cf081ce3233ed2a993c899e9605a5",
                "payer": {
                    "topic_id": "8952", "floor": 1,
                    "digest": "3a321ce4bd3b90bd4937e9b371d7fe3990b51295ba33fa2f7cbec1a725235b9e",
                },
            },
        ],
    },
    "9995": {
        "status": "Completion", "topic_id": "9995", "floor": 50, "kind": "结项报告",
        "digest": "bee5c29ff669572de3535dc25d2e6a6f6110c4bf1e3a5262d066688884fbbf7c",
        "payments": [
            {
                "tx_hash": "0x6a66ce11d2ae2ee43a39bb0f68c1f1febc7cc9de5b63887bc725b0fc77e8a736",
                "chain": "ckb", "unit": "USDI", "value": "400",
                "block": 18782723, "index": 0, "match": True,
                "topic_id": "9995", "floor": 50,
                "digest": "bee5c29ff669572de3535dc25d2e6a6f6110c4bf1e3a5262d066688884fbbf7c",
                "recipient": {
                    "topic_id": "9995", "floor": 15,
                    "digest": "07deb5e4c923e02b635a172c451659de911cf835dfef30e5287d42e5597e78ef",
                },
            },
            {
                "tx_hash": "0x7481daa872c9d775b741a1061a1512f87c8cc62b55c4930040da2a928e5c064f",
                "chain": "ckb", "unit": "USDI", "value": "1000",
                "block": 19275729, "index": 0, "match": True,
                "topic_id": "9995", "floor": 50,
                "digest": "bee5c29ff669572de3535dc25d2e6a6f6110c4bf1e3a5262d066688884fbbf7c",
                "recipient": {
                    "topic_id": "9995", "floor": 15,
                    "digest": "07deb5e4c923e02b635a172c451659de911cf835dfef30e5287d42e5597e78ef",
                },
            },
            {
                "tx_hash": "0x1cf778603707f58c8f785d1a61c4f29243c01c61c18386470ca48e401a87ade5",
                "chain": "ethereum", "unit": "USDT", "value": "600",
                "block": 25630543, "index": 7, "match": True,
                "topic_id": "9995", "floor": 50,
                "digest": "bee5c29ff669572de3535dc25d2e6a6f6110c4bf1e3a5262d066688884fbbf7c",
                "recipient": {
                    "topic_id": "9995", "floor": 49,
                    "digest": "538c34d89a21b67487c42b73dcd2851d1ce1de8b7786db0dc040d75de7a3cb79",
                },
            },
        ],
    },
    "10098": {
        "status": "Completion", "topic_id": "10098", "floor": 34, "kind": "结项报告",
        "digest": "86945f0923b3e0927c94bdc482b2d757a12d3be484f4e96bb450b2fc5a22c7e8",
        "payments": [
            {
                "tx_hash": "0xf5278d9019f4f0549d5e0e7959fc1d8e802e194581bad5ee74e08678387a40ba",
                "chain": "ckb", "unit": "USDI", "value": "140",
                "block": 19080690, "index": 0, "match": True,
                "topic_id": "10098", "floor": 34,
                "digest": "86945f0923b3e0927c94bdc482b2d757a12d3be484f4e96bb450b2fc5a22c7e8",
                "recipient": {
                    "topic_id": "10098", "floor": 34,
                    "digest": "86945f0923b3e0927c94bdc482b2d757a12d3be484f4e96bb450b2fc5a22c7e8",
                },
            },
            {
                "tx_hash": "0x2a685fb4f67359a362128ae64e44cd1de485e7b81c3d70671dc1cf4c01c55575",
                "chain": "ckb", "unit": "USDI", "value": "560",
                "block": 19727590, "index": 0, "match": True,
                "topic_id": "10098", "floor": 34,
                "digest": "86945f0923b3e0927c94bdc482b2d757a12d3be484f4e96bb450b2fc5a22c7e8",
                "recipient": {
                    "topic_id": "10098", "floor": 33,
                    "digest": "7c4055adb540cfd3798677fb1a47c3326a3de236fbe9e8f31c25b4830a6926e0",
                },
            },
        ],
    },
    "10212": {
        "status": "Completion", "topic_id": "10212", "floor": 43, "kind": "结项报告",
        "digest": "5a05c9a8b0615f6a940eb34a57bd11339f65866fe2abafab0fab12938dbd1cec",
        "payments": [
            {
                "tx_hash": "0xbbafcdb1903b6db53befc7bcc14283a0f70ea07db4c3c01356d2177ea527c084",
                "chain": "ckb", "unit": "CKB", "value": "281800",
                "block": 19380672, "index": 0, "match": True,
                "topic_id": "10212", "floor": 43,
                "digest": "5a05c9a8b0615f6a940eb34a57bd11339f65866fe2abafab0fab12938dbd1cec",
                "recipient": {
                    "topic_id": "10212", "floor": 7,
                    "digest": "73e07d27c7ebe255823a0a406b842208ae25197a7573bf13e88594eef0127ce4",
                },
            },
            {
                "tx_hash": "0x40fa021f0c8c3fe735051e419c24f5c88985d191ee9c363cb662919e465620ee",
                "chain": "ckb", "unit": "CKB", "value": "431800",
                "block": 19616259, "index": 0, "match": True,
                "topic_id": "10212", "floor": 43,
                "digest": "5a05c9a8b0615f6a940eb34a57bd11339f65866fe2abafab0fab12938dbd1cec",
                "recipient": {
                    "topic_id": "10212", "floor": 7,
                    "digest": "73e07d27c7ebe255823a0a406b842208ae25197a7573bf13e88594eef0127ce4",
                },
            },
            {
                "tx_hash": "0x26ea40585bb2fc5e0b918940d7a14760180f73efcd21cb455a83943198dbf724",
                "chain": "ckb", "unit": "CKB", "value": "400001",
                "block": 19992527, "index": 0, "match": True,
                "topic_id": "10212", "floor": 43,
                "digest": "5a05c9a8b0615f6a940eb34a57bd11339f65866fe2abafab0fab12938dbd1cec",
                "recipient": {
                    "topic_id": "10212", "floor": 7,
                    "digest": "73e07d27c7ebe255823a0a406b842208ae25197a7573bf13e88594eef0127ce4",
                },
            },
            {
                "tx_hash": "0x30bc50ce75052d3a04565b476366eebd96f61f011bdce48e18b8223b977a932b",
                "chain": "ckb", "unit": "CKB", "value": "695399.99985318",
                "block": 20473199, "index": 0, "match": True,
                "topic_id": "10212", "floor": 43,
                "digest": "5a05c9a8b0615f6a940eb34a57bd11339f65866fe2abafab0fab12938dbd1cec",
                "recipient": {
                    "topic_id": "10212", "floor": 7,
                    "digest": "73e07d27c7ebe255823a0a406b842208ae25197a7573bf13e88594eef0127ce4",
                },
            },
        ],
    },
    "10008": {
        "status": "Completion", "topic_id": "10008", "floor": 61, "kind": "结项报告",
        "digest": "8fc29ee2c3a009b96574742ed626a7b54118043e4d19be8ab8601858959b70e6",
        "payments": [
            {
                "tx_hash": "0xd568abfd7872aecb63b75845f1c717d735e4ce255e490745a7b83c09568c5e8d",
                "chain": "ckb", "unit": "CKB", "value": "133156",
                "block": 18817489, "index": 0, "match": True,
                "topic_id": "10008", "floor": 61,
                "digest": "8fc29ee2c3a009b96574742ed626a7b54118043e4d19be8ab8601858959b70e6",
                "recipient": {
                    "topic_id": "10008", "floor": 20,
                    "digest": "58fd9738d04151b852b01bd4b7f4bd8a235d1e876abc4832cb29b9e3c39ca5fe",
                },
            },
            {
                "tx_hash": "0x2f9a54978c52b166197ca4c0828d8ca872d6e094e4aebab86d382ffa429fc66d",
                "chain": "ckb", "unit": "CKB", "value": "266312",
                "block": 19080478, "index": 0, "match": True,
                "topic_id": "10008", "floor": 61,
                "digest": "8fc29ee2c3a009b96574742ed626a7b54118043e4d19be8ab8601858959b70e6",
                "recipient": {
                    "topic_id": "10008", "floor": 20,
                    "digest": "58fd9738d04151b852b01bd4b7f4bd8a235d1e876abc4832cb29b9e3c39ca5fe",
                },
            },
            {
                "tx_hash": "0xe7afba9e005d71eb49e424c7f3b0709e8b3d17994995c9bc7fc3298c44296858",
                "chain": "ckb", "unit": "CKB", "value": "266312",
                "block": 19381839, "index": 0, "match": True,
                "topic_id": "10008", "floor": 61,
                "digest": "8fc29ee2c3a009b96574742ed626a7b54118043e4d19be8ab8601858959b70e6",
                "recipient": {
                    "topic_id": "10008", "floor": 20,
                    "digest": "58fd9738d04151b852b01bd4b7f4bd8a235d1e876abc4832cb29b9e3c39ca5fe",
                },
            },
        ],
    },
    "10338": {
        "status": "Completion", "topic_id": "10338", "floor": 33, "kind": "结项报告",
        "digest": "70b60fd230eae01f3ae9b560b19eb7572b78d2a7e10e5fb1972e270504f7e08b",
        "payments": [
            {
                "tx_hash": "0x3bbaecf1b871643edb1fd635c399cf502cfad1ae22fe89851859cf01a380aa16",
                "chain": "ckb", "unit": "CKB", "value": "189474",
                "block": 19797951, "index": 0, "match": True,
                "topic_id": "10338", "floor": 33,
                "digest": "70b60fd230eae01f3ae9b560b19eb7572b78d2a7e10e5fb1972e270504f7e08b",
                "recipient": {
                    "topic_id": "10338", "floor": 7,
                    "digest": "5cd082ea00da0b0616c1d8972cd1b8ca4929e840d2d79fedf9d6a29375983720",
                },
            },
            {
                "tx_hash": "0x31407495c696ac2b78ff7d75cae4b55098db676eb9959c385a5c42b0024f98d2",
                "chain": "ckb", "unit": "CKB", "value": "757895",
                "block": 20782812, "index": 0, "match": True,
                "topic_id": "10338", "floor": 33,
                "digest": "70b60fd230eae01f3ae9b560b19eb7572b78d2a7e10e5fb1972e270504f7e08b",
                "recipient": {
                    "topic_id": "10338", "floor": 7,
                    "digest": "5cd082ea00da0b0616c1d8972cd1b8ca4929e840d2d79fedf9d6a29375983720",
                },
            },
        ],
    },
    "10448": {
        "status": "Completion", "topic_id": "10448", "floor": 32, "kind": "结项报告",
        "digest": "88a1d7e6cefe5c2a3a2831b31571f6e496a0d4d915bb93d128f159679a90dc3a",
        "payments": [
            {
                "tx_hash": "0x60a5b52445e856d3f74a3cda21378e8880bcbd919296ea8c1b2dec618b336c1f",
                "chain": "ckb", "unit": "CKB", "value": "216868",
                "block": 20152635, "index": 0, "match": True,
                "topic_id": "10448", "floor": 9,
                "digest": "6ad3c7a81b3ebb5971de862d749f3271aae0086bb8a8579ba2561686231161fd",
                "recipient": {
                    "topic_id": "10448", "floor": 8,
                    "digest": "df0ad7544c90442a0f7dd3a08b2e4a67261a1cf7e38c8d69edd8a35f86289f39",
                },
            },
            {
                "tx_hash": "0x4bbe71affee4b0c32fd2afc99cc0266d9bbbeef0358e2a07d255de3732befef2",
                "chain": "ckb", "unit": "CKB", "value": "867472",
                "block": 21043980, "index": 0, "match": True,
                "topic_id": "10448", "floor": 30,
                "digest": "02896d2ff2bb0f78fe0831267e8e58dcd0aaf03833f6491866bf38acc767e949",
                "recipient": {
                    "topic_id": "10448", "floor": 8,
                    "digest": "df0ad7544c90442a0f7dd3a08b2e4a67261a1cf7e38c8d69edd8a35f86289f39",
                },
            },
        ],
    },
    "10644": {
        "status": "Completion", "topic_id": "10644", "floor": 48, "kind": "结项决定",
        "digest": "da88e812c3e2f0cfd7e158fe33d864c075d4e33bf85b77167c6e3ac1c00a8149",
        "payments": [
            {
                "tx_hash": "0x6d725557de503c75d3863778bac5ba13359eac3aabfb61a2e262e048cd1f5cde",
                "chain": "ckb", "unit": "CKB", "value": "139527",
                "block": 20473258, "index": 0, "match": True,
                "topic_id": "10644", "floor": 14,
                "digest": "2767fff9472836a14576f4d320097eca0aa03726758a1c225b471f37e22602d5",
                "recipient": {
                    "topic_id": "10644", "floor": 11,
                    "digest": "87c87b9e840fe5ff2be3feb65249f1a72de1781ad355fc49c8061935f1a6fd82",
                },
            },
            {
                "tx_hash": "0x8f997d068f1d1ca030a6c0d9fab361d814d942eac2d43ce65170a42fa9111985",
                "chain": "ckb", "unit": "CKB", "value": "558107",
                "block": 21266196, "index": 0, "match": True,
                "topic_id": "10644", "floor": 48,
                "digest": "da88e812c3e2f0cfd7e158fe33d864c075d4e33bf85b77167c6e3ac1c00a8149",
                "recipient": {
                    "topic_id": "10644", "floor": 11,
                    "digest": "87c87b9e840fe5ff2be3feb65249f1a72de1781ad355fc49c8061935f1a6fd82",
                },
            },
        ],
    },
    "10562": {
        "status": "Completion", "topic_id": "10562", "floor": 34, "kind": "结项报告",
        "digest": "5444c5e9a927c7be848b44a0f299add835712b4f487d6da776257f3c3fcf830b",
        "payments": [
            {
                "tx_hash": "0x9ef352a1f61052f8f61007c1d7325d90d8a90e345f88dcd169342a6f6bc7bd6a",
                "chain": "ckb", "unit": "CKB", "value": "240964",
                "block": 20152690, "index": 0, "match": True, "indirect": True,
                "topic_id": "10562", "floor": 34,
                "digest": "5444c5e9a927c7be848b44a0f299add835712b4f487d6da776257f3c3fcf830b",
                "recipient": {
                    "topic_id": "10562", "floor": 3,
                    "digest": "faa69b0dc7b34a6f4bd72e1a8964394858ce8301f1b0c4cd6c0f5db67cd79bcf",
                },
            },
            {
                "tx_hash": "0x3581b5e85a4582a4839097f1e049463a18ff86119180157836d3ab170da48b5a",
                "chain": "ckb", "unit": "CKB", "value": "963856",
                "block": 20937559, "index": 0, "match": True,
                "topic_id": "10562", "floor": 34,
                "digest": "5444c5e9a927c7be848b44a0f299add835712b4f487d6da776257f3c3fcf830b",
                "recipient": {
                    "topic_id": "10562", "floor": 9,
                    "digest": "9cefdf3fa338808b0c87bffacaa1960adef5e0d1fc32f2b0abe62ab62d7443fe",
                },
            },
        ],
    },
    "10385": {
        "status": "Completion", "topic_id": "10385", "floor": 31, "kind": "结项报告",
        "digest": "ee40582aa71b78d6faa03c3ba2806b225f64dc911e725b94d37f560761c9d239",
        "payments": [
            {
                "tx_hash": "0x464600c0cae209646607b5d96e97a81710756b5601c85a88e7d9c0f3e372b439",
                "chain": "ckb", "unit": "CKB", "value": "198123",
                "block": 19716337, "index": 0, "match": True, "indirect": True,
                "topic_id": "10385", "floor": 6,
                "digest": "dfb3e043d01c3d2f8d8c45a8a61d50a52b9d28e744e57f9ed9fbd56b7c0345f4",
                "recipient": {
                    "topic_id": "10385", "floor": 5,
                    "digest": "560c8ea0fed80e1ca6e739021801251c324a6b119a80acd1308d97fd9be54581",
                },
            },
            {
                "tx_hash": "0x16c176f33817d2803cf9555661609fa49b481bf36f0c75cd0fe5033bf5db9ff8",
                "chain": "ckb", "unit": "CKB", "value": "198123",
                "block": 20152706, "index": 0, "match": True,
                "topic_id": "10385", "floor": 31,
                "digest": "ee40582aa71b78d6faa03c3ba2806b225f64dc911e725b94d37f560761c9d239",
                "recipient": {
                    "topic_id": "10385", "floor": 5,
                    "digest": "560c8ea0fed80e1ca6e739021801251c324a6b119a80acd1308d97fd9be54581",
                },
            },
            {
                "tx_hash": "0x2444ec3e79aacdfe155614ff1b91bd9348bf38baede9091d8ebc3efae2a3bfe1",
                "chain": "ckb", "unit": "CKB", "value": "247654",
                "block": 20473203, "index": 0, "match": True,
                "topic_id": "10385", "floor": 31,
                "digest": "ee40582aa71b78d6faa03c3ba2806b225f64dc911e725b94d37f560761c9d239",
                "recipient": {
                    "topic_id": "10385", "floor": 5,
                    "digest": "560c8ea0fed80e1ca6e739021801251c324a6b119a80acd1308d97fd9be54581",
                },
            },
        ],
    },
    "10698": {
        "status": "Closure", "topic_id": "10698", "floor": 5, "kind": "未立项",
        "digest": "77670da0c06e7af14f95d1e41c253e40f1a1f76409aae45d52687ea1ba469020",
        "payments": [],
    },
    "10390": {
        "status": "Closure", "topic_id": "10390", "floor": 7, "kind": "未立项",
        "digest": "ad0a2351632d1ea58e1d325a6707d978f00aca59ce13601e0e133504672e818c",
        "payments": [],
    },
    "10148": {
        "status": "Closure", "topic_id": "10148", "floor": 6, "kind": "未立项",
        "digest": "adaeb3155a3cf59dd2cd5df3f7dda8a932a1e526799ecd964c63db815387604f",
        "payments": [],
    },
    "10214": {
        "status": "Closure", "topic_id": "10214", "floor": 6, "kind": "未立项",
        "digest": "fabebcfafb09d8f29da71e1b2f7848fd38663adf494113c741f4b722dc5ff1d2",
        "payments": [],
    },
    "10131": {
        "status": "Closure", "topic_id": "10131", "floor": 19, "kind": "终止公告",
        "digest": "b3c49d7a097162e32f4c499bc39c8296492b308d964223755042e7b849b3f0e4",
        "payments": [
            {
                "tx_hash": "0xd629582ce9447337d7341472667d1b72a4109facb08072eab5fef41489869f58",
                "chain": "ckb", "unit": "USDI", "value": "10",
                "block": 19080596, "index": 0, "match": True,
                "topic_id": "10131", "floor": 19,
                "digest": "b3c49d7a097162e32f4c499bc39c8296492b308d964223755042e7b849b3f0e4",
                "recipient": {
                    "topic_id": "10131", "floor": 7,
                    "digest": "80fefcef658ace187cabe17306f162978dad2f9205eda95ac27b2811b32cf995",
                },
            },
            {
                "tx_hash": "0xf4b0600801f42dccf8c7c654305c9d13899f4f00ceb46a231ffae2893f9e6738",
                "chain": "ckb", "unit": "CKB", "value": "6743",
                "block": 19080612, "index": 0, "match": True,
                "topic_id": "10131", "floor": 19,
                "digest": "b3c49d7a097162e32f4c499bc39c8296492b308d964223755042e7b849b3f0e4",
                "recipient": {
                    "topic_id": "10131", "floor": 7,
                    "digest": "80fefcef658ace187cabe17306f162978dad2f9205eda95ac27b2811b32cf995",
                },
            },
        ],
    },
    "9824": {
        "status": "Closure", "topic_id": "9824", "floor": 30, "kind": "终止公告",
        "digest": "757acabb2683600b79cd9a7cd170477857ae080a13f0f11d69117bdb983e9e3d",
        "payments": [
            {
                "tx_hash": "0xdb13002433fbdcccf0bdf7a65106b35fb56c19c16f7888e3616d2b8a5cea4e49",
                "chain": "ckb", "unit": "CKB", "value": "36765",
                "block": 18299006, "index": 0, "match": False,
                "topic_id": "9824", "floor": 30,
                "digest": "757acabb2683600b79cd9a7cd170477857ae080a13f0f11d69117bdb983e9e3d",
                "payer": {
                    "topic_id": "9824", "floor": 1,
                    "digest": "fb243c8e6b80a18b1fdf147d8e4c013276d5f5210218d8ab82dddc8d65df3401",
                },
            },
        ],
    },
    "10326": {
        "status": "Closure", "topic_id": "10326", "floor": 24, "kind": "终止公告",
        "digest": "0a9bbc7f78486242be7151eb9e919a4af7d975c79447ec560b6fa9889b76685f",
        "payments": [
            {
                "tx_hash": "0xb11d48918d809bb298907abaa2c5862d1abc9acab8c1bd7265f11cf902a1691d",
                "chain": "ckb", "unit": "CKB", "value": "157895",
                "block": 19797855, "index": 0, "match": True,
                "topic_id": "10326", "floor": 14,
                "digest": "76edcfdfa104308648482b901527526eae8805bae205391d52576a472602d6dd",
                "recipient": {
                    "topic_id": "10326", "floor": 13,
                    "digest": "37d9a4bb7d77c7570edb7d5e134a1bf08d6d8c0de40eface5c30487e1ab4b814",
                },
            },
        ],
    },
    "10487": {
        "status": "Closure", "topic_id": "10487", "floor": 30, "kind": "终止公告",
        "digest": "35b8b1b9164e7ee9059e66d6ad62950e84d7b359a92084f6afb337e538707d50",
        "payments": [
            {
                "tx_hash": "0xd748d4f8d2e80837e11cca7c7cf56c6fb8a79781db3bf89d5c52967ce6761730",
                "chain": "ckb", "unit": "CKB", "value": "121952",
                "block": 20194493, "index": 0, "match": True,
                "topic_id": "10487", "floor": 24,
                "digest": "106d785e89a7057a8a61afed5d0ee9dc0acd8af72f3cac5719ab0cab639ec85f",
                "recipient": {
                    "topic_id": "10487", "floor": 23,
                    "digest": "9e3cb77111bc5352106f7c8b683464414dc791a271a479236898b5c364fcff71",
                },
            },
        ],
    },
    "9863": {
        "status": "Closure", "topic_id": "9863", "floor": 1, "kind": "终止公告",
        "digest": "680338c780455d94bf4fb5dcec3d74b3e7f0b97f4942cc056f718da9a39ac99d",
        "payments": [
            {
                "tx_hash": "0xafb175bb5cff8aa6b78a8b6ad2f1fcc854cc603b92d2740dc264a0108ce94762",
                "chain": "ckb", "unit": "CKB", "value": "44445",
                "block": 18064211, "index": 0, "match": False,
                "topic_id": "9863", "floor": 1,
                "digest": "680338c780455d94bf4fb5dcec3d74b3e7f0b97f4942cc056f718da9a39ac99d",
                "payer": {
                    "topic_id": "9731", "floor": 1,
                    "digest": "64758f396457c0a8def13f4577df070d2138900242004b2f8269946e69879495",
                },
            },
            {
                "tx_hash": "0xce289320e97b01b84e0c8f337fcbd4dc6064ae2b7b8c49183d4d1558ce45a558",
                "chain": "ckb", "unit": "USDI", "value": "120",
                "block": 18064236, "index": 0, "match": False,
                "topic_id": "9863", "floor": 1,
                "digest": "680338c780455d94bf4fb5dcec3d74b3e7f0b97f4942cc056f718da9a39ac99d",
                "payer": {
                    "topic_id": "9731", "floor": 1,
                    "digest": "64758f396457c0a8def13f4577df070d2138900242004b2f8269946e69879495",
                },
            },
        ],
    },
}
