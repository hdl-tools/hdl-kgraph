// `wrap` is in `mid` and, one level higher, in `top`: so is the `leaf` inside it (#662).
module leaf (input logic ca, cb, d);
  logic r, s;
  always_ff @(posedge ca) r <= d;
  always_ff @(posedge cb) s <= r;
endmodule

module wrap (input logic ca, cb, d);
  leaf w (.ca(ca), .cb(cb), .d(d));
endmodule

module mid (input logic ca, cb, d);
  wrap h (.ca(ca), .cb(cb), .d(d));
endmodule

module top (input logic ca, cb, d);
  mid p (.ca(ca), .cb(cb), .d(d));
  mid p2 (.ca(ca), .cb(cb), .d(d));
  wrap u (.ca(ca), .cb(cb), .d(d));
endmodule
