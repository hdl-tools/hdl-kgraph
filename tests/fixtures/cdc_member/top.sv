// Members of a struct, read in ways the grammar takes for the call of a method
// (#620). `s`, `t`, `es`, `sa` and `v` are launched by ca; the tests edit the
// line `always_ff @(posedge cb) ...`.
package member_pkg;
  typedef struct packed {logic a; logic b;} pair_t;
  typedef enum logic [1:0] {A, B, C} state_t;
  localparam int K = 1;
  localparam pair_t KP = 2'b01;
endpackage

module cap (input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule

module sync (input logic cb, d, output logic q);
  logic m;
  always_ff @(posedge cb) begin
    m <= d;
    q <= m;
  end
endmodule

module top import member_pkg::*; (
    input logic ca, cb, d, e, en, input logic [1:0] dv, input logic [3:0] d4,
    output logic q, output logic [1:0] qv);
  typedef struct packed {pair_t x; logic last; logic y;} deep_t;
  pair_t s;
  pair_t sa [4];
  deep_t t;
  state_t es;
  logic [3:0] v;
  logic n, m;
  always_ff @(posedge ca) begin
    s <= dv;
    t <= d4;
    es <= state_t'(dv);
    sa[1] <= dv;
    v <= d4;
  end
  always_ff @(posedge cb) q <= (s.a);
endmodule
