// The enable is one bit of a concatenation, and only `s` is the synchronized request (#765).
// `w[2]` is `s`; `w[1]` is `y.a`, a flop of the other clock; `w[0]` is `y.b`.
package kinds;
  typedef struct packed {logic a, b;} pair_t;
endpackage

module copy #(parameter W = 3) (input logic [W-1:0] d, output logic [W-1:0] q);
  assign q = d;
endmodule

module top (input logic ca, cb, req, d, d2, e, output logic q);
  import kinds::*;
  logic a, m, s, x;
  logic [2:0] w;
  pair_t y;
  always_ff @(posedge cb) begin a <= req; x <= d; y.a <= e; end
  always_ff @(posedge ca) begin m <= a; s <= m; y.b <= d2; end
  assign w = {s, y.a, y.b};
  always_ff @(posedge ca) if (w[1]) q <= x;
endmodule
