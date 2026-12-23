-- Every kind of name twice, told apart by case only: the entities \Leaf\
-- (crosses ca -> cb) and \leaf\ (cb only), the labels \U_A\ and \u_a\, the
-- ports \D\ and \d\, the generics \W\ and \w\, the generate loops \G\ and \g\.
library ieee; use ieee.std_logic_1164.all;
package \Pkg\ is
  constant \C\ : integer := 1;
end package;
package \pkg\ is
  constant \c\ : integer := 2;
end package;
library ieee; use ieee.std_logic_1164.all;
use work.\Pkg\.all;
entity \Leaf\ is
  generic (\W\ : integer := 1; \w\ : integer := 2);
  port (ca, cb, \D\, \d\ : in std_logic; \Q\ : out std_logic);
end entity;
architecture \Rtl\ of \Leaf\ is
  signal \N/a\ : std_logic;
begin
  \P\ : process (ca) begin if rising_edge(ca) then \N/a\ <= \D\; end if; end process;
  \p\ : process (cb) begin if rising_edge(cb) then \Q\ <= \N/a\ and \d\; end if; end process;
end architecture;
library ieee; use ieee.std_logic_1164.all;
use work.\pkg\.all;
entity \leaf\ is
  port (cb, \D\, \d\ : in std_logic; \Q\ : out std_logic);
end entity;
architecture rtl of \leaf\ is
begin
  process (cb) begin if rising_edge(cb) then \Q\ <= \D\ xor \d\; end if; end process;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity top is
  port (ca, cb, \X\, \x\ : in std_logic; q : out std_logic_vector(3 downto 0));
end entity;
architecture rtl of top is
  type pair is record \A\, \a\ : std_logic; end record;
  component \leaf\ is
    port (cb, \D\, \d\ : in std_logic; \Q\ : out std_logic);
  end component;
  signal \R\, \r\ : pair;
begin
  \U_A\ : entity work.\Leaf\(\Rtl\)
    generic map (\w\ => 3, \W\ => 4)
    port map (ca => ca, cb => cb, \d\ => \x\, \D\ => \X\, \Q\ => q(0));
  \u_a\ : \leaf\ port map (cb => cb, \D\ => \X\, \d\ => \x\, \Q\ => q(1));
  \R\.\A\ <= \X\;
  \G\ : for \I\ in 0 to 1 generate
    \U\ : entity work.\Leaf\ port map (ca => ca, cb => cb, \D\ => \X\, \d\ => \x\, \Q\ => open);
  end generate;
  \g\ : for i in 0 to 1 generate
    \U\ : entity work.\leaf\ port map (cb => cb, \D\ => \r\.\a\, \d\ => \x\, \Q\ => open);
  end generate;
end architecture;
