// #587: a package that hands a constant of another one on.
package again;
  import pk::*;
  export pk::K;
  localparam int M = K;
endpackage

package other;
  parameter int K = 5;
endpackage
