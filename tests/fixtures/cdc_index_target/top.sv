// The register behind a run-time index of an `assign` target decides which bit
// changes (#623). `i` and `iv` are launched by ca; the tests edit the line
// `assign w[i] = e;`.
package index_pkg;
  localparam int PK = 0;
  typedef enum logic {E0, E1} state_t;
endpackage

module sync (input logic cb, d, output logic q);
  logic m;
  always_ff @(posedge cb) begin
    m <= d;
    q <= m;
  end
endmodule

module top import index_pkg::*; #(parameter int G = 0) (
    input logic ca, cb, d, e, input logic [1:0] dv,
    output logic [1:0] q, output logic p, x);
  typedef struct packed {logic a; logic b;} pair_t;
  localparam int K = 0;
  logic i, a_q, n;
  logic [1:0] iv, w;
  pair_t sa [2];
  always_ff @(posedge ca) begin
    i <= d;
    iv <= dv;
    a_q <= d;
  end
  assign w[i] = e;
  always_ff @(posedge cb) q <= w;
  always_ff @(posedge cb) p <= sa[0].a;
  sync u (.cb(cb), .d(n), .q(x));
endmodule
