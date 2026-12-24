// #660: registers that only `++`, `--` or a streaming target writes. In each
// module the register `s` (or `t`) is written on `ca` and read on `cb`.
package pk;
  task automatic bump(inout logic [3:0] v);
    v++;
  endtask
endpackage

module post_inc(input logic ca, cb, output logic [3:0] y);
  logic [3:0] s;
  always_ff @(posedge ca) s++;
  always_ff @(posedge cb) y <= s;
endmodule

module pre_inc(input logic ca, cb, output logic [3:0] y);
  logic [3:0] s;
  always_ff @(posedge ca) ++s;
  always_ff @(posedge cb) y <= s;
endmodule

module post_dec(input logic ca, cb, output logic [3:0] y);
  logic [3:0] s;
  always @(posedge ca) s--;
  always @(posedge cb) y <= s;
endmodule

module stream(input logic ca, cb, input logic [3:0] x, output logic [3:0] y);
  logic [3:0] s;
  always_ff @(posedge ca) {<<{s}} <= x;
  always_ff @(posedge cb) y <= s;
endmodule

module stream_parts(input logic ca, cb, input logic [4:0] x, output logic [4:0] y);
  logic [3:0] s;
  logic t;
  always_ff @(posedge ca) {<<2{{>>{t}}, {s[3:2], s[1:0]}}} <= x;
  always_ff @(posedge cb) y <= {t, s};
endmodule

module stream_assign(input logic ca, cb, input logic [3:0] x, output logic [3:0] y);
  logic [3:0] r, s;
  always_ff @(posedge ca) r <= x;
  assign {<<{s}} = r;
  always_ff @(posedge cb) y <= s;
endmodule

module member(input logic ca, cb, output logic [3:0] y);
  struct packed {logic [3:0] a, b;} s;
  always_ff @(posedge ca) s.a++;
  always_ff @(posedge cb) y <= s.a;
endmodule

module element(input logic ca, cb, input logic [1:0] k, output logic y);
  logic [3:0] s;
  always_ff @(posedge ca) s[k]++;
  always_ff @(posedge cb) y <= s[0];
endmodule

module comb(input logic ca, cb, input logic [3:0] x, output logic [3:0] y);
  logic [3:0] r, s;
  always_ff @(posedge ca) r <= x;
  always_comb begin s = r; s++; end
  always_ff @(posedge cb) y <= s;
endmodule

module in_value(input logic ca, cb, output logic [3:0] q, y);
  logic [3:0] s;
  always_ff @(posedge ca) q <= s++;
  always_ff @(posedge cb) y <= s;
endmodule

module in_condition(input logic ca, cb, output logic q, output logic [3:0] y);
  logic [3:0] s;
  always_ff @(posedge ca) if (s++ > 3) q <= 1;
  always_ff @(posedge cb) y <= s;
endmodule

module in_task(input logic ca, cb, output logic [3:0] y);
  logic [3:0] s;
  task bump(); s++; endtask
  always_ff @(posedge ca) bump();
  always_ff @(posedge cb) y <= s;
endmodule

module in_function(input logic ca, cb, output logic [3:0] y);
  logic [3:0] s;
  function void bump(); s--; endfunction
  always_ff @(posedge ca) bump();
  always_ff @(posedge cb) y <= s;
endmodule

module in_package_task(input logic ca, cb, output logic [3:0] y);
  logic [3:0] s;
  always_ff @(posedge ca) pk::bump(s);
  always_ff @(posedge cb) y <= s;
endmodule

module task_output(input logic ca, cb, input logic [3:0] x, output logic [3:0] y);
  logic [3:0] s;
  task load(output logic [3:0] v); v = x; endtask
  always_ff @(posedge ca) load({<<{s}});
  always_ff @(posedge cb) y <= s;
endmodule

// A counter beside a two-flop synchronizer takes no stage from it.
module beside_sync(input logic ca, cb, d, output logic q);
  logic s, m;
  logic [3:0] n;
  always_ff @(posedge ca) s <= d;
  always_ff @(posedge cb) begin
    n++;
    m <= s;
    q <= m;
  end
endmodule

// The value loaded after `s++` is the new one, so no second stage.
module read_behind(input logic ca, cb, d, output logic q);
  logic s, m;
  always_ff @(posedge ca) s <= d;
  always_ff @(posedge cb) begin
    m = s;
    m++;
    q <= m;
  end
endmodule
