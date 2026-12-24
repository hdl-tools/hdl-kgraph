// A register that writes its hold case out (#621): `else q <= q;` is no second
// flop behind the first. `a_q` is launched by ca; the tests replace the
// process on cb.
module cell_en (input logic ck, en, d, output logic q);
  always_ff @(posedge ck) if (en) q <= d; else q <= q;
endmodule

module top (
    input logic ca, cb, d, e, en, rst_n, input logic [1:0] dv,
    output logic q, p, output logic [1:0] qv);
  typedef struct packed {logic a; logic b;} pair_t;
  logic a_q, m, n;
  logic [1:0] r_q, s, t;
  logic [2:0] v;
  pair_t u;
  always_ff @(posedge ca) begin
    a_q <= d;
    r_q <= dv;
  end
  always_ff @(posedge cb) if (en) q <= a_q; else q <= q;
endmodule
