// #272: a synchronizer written inside a task a clocked process calls.
// `a` crosses clk_a -> clk_b; the process calling the task is walked as if the
// task's body were written at the call, with each formal renamed to its actual.
// `q` is loaded under a condition on m2 (logic after the synchronizer).

package ts_pkg;
  // A package task can only touch its arguments: inout copy-in/copy-out.
  task automatic sync_io(input logic i, inout logic s1, inout logic s2);
    s2 = s1;
    s1 = i;
  endtask
endpackage

// nonblocking 2-flop in a task: n_flop/2.
module ts_nb(input logic clk_a, clk_b, d, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  task sync2(); m1 <= a; m2 <= m1; endtask
  always @(posedge clk_b) sync2();
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule

// blocking, reverse order (m2 reads m1 before it is set): n_flop/2.
module ts_rev(input logic clk_a, clk_b, d, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  task sync2(); m2 = m1; m1 = a; endtask
  always @(posedge clk_b) sync2();
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule

// blocking, m2 reads the new m1: one flop.
module ts_bb(input logic clk_a, clk_b, d, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  task sync2(); m1 = a; m2 = m1; endtask
  always @(posedge clk_b) sync2();
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule

// a task's blocking copy, then a nonblocking stage in the caller: one flop.
module ts_cp(input logic clk_a, clk_b, d, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  task cp(); m1 = a; endtask
  always @(posedge clk_b) begin cp(); m2 <= m1; end
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule

// a function call is logic: one flop with logic in the chain.
module ts_fn(input logic clk_a, clk_b, d, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  function logic id(input logic i); return i; endfunction
  always @(posedge clk_b) begin m1 = id(a); m2 <= m1; end
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule

// formals bound to the stages (named and positional): n_flop/2.
module ts_args(input logic clk_a, clk_b, d, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  task sync_io(input logic i, inout logic s1, inout logic s2); s2 = s1; s1 = i; endtask
  always @(posedge clk_b) sync_io(a, .s2(m2), .s1(m1));
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule

// the package task above: n_flop/2.
module ts_pkgcall(input logic clk_a, clk_b, d, output logic q);
  import ts_pkg::*;
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  always @(posedge clk_b) sync_io(a, m1, m2);
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule

// an output formal set after the caller's nonblocking read: n_flop/2.
module ts_out(input logic clk_a, clk_b, d, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  task load(input logic i, output logic o); o = i; endtask
  always @(posedge clk_b) begin m2 <= m1; load(a, m1); end
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule

// --- not inlined: the call keeps its conservative facts (logic_in_chain) ---

// a timing control in the task.
module ts_delay(input logic clk_a, clk_b, d, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  task sync2(); m1 <= a; #1 m2 <= m1; endtask
  always @(posedge clk_b) sync2();
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule

// a recursive task.
module ts_rec(input logic clk_a, clk_b, d, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  task automatic sync2(input int n); m1 <= a; m2 <= m1; if (n > 0) sync2(n - 1); endtask
  always @(posedge clk_b) sync2(0);
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule

// an argument that is not a bare net.
module ts_expr(input logic clk_a, clk_b, d, output logic q);
  logic a, m1, m2;
  always_ff @(posedge clk_a) a <= d;
  task sync_io(input logic i, inout logic s1, inout logic s2); s2 = s1; s1 = i; endtask
  always @(posedge clk_b) sync_io(a | 1'b0, m1, m2);
  always @(posedge clk_b) if (m2) q <= 1; else q <= 0;
endmodule
